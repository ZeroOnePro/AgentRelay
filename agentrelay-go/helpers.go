package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	sitter "github.com/tree-sitter/go-tree-sitter"
	javascript "github.com/tree-sitter/tree-sitter-javascript/bindings/go"
	python "github.com/tree-sitter/tree-sitter-python/bindings/go"
	typescript "github.com/tree-sitter/tree-sitter-typescript/bindings/go"
)

func commandChild(command *exec.Cmd) error {
	command.Stdout, command.Stderr = os.Stdout, os.Stderr
	err := command.Run()
	var failure *exec.ExitError
	if errors.As(err, &failure) {
		return exitStatus(max(failure.ExitCode(), 1))
	}
	if errors.Is(err, exec.ErrNotFound) || errors.Is(err, os.ErrNotExist) {
		fmt.Fprintln(os.Stderr, "Executable not found:", command.Args[0])
		return exitStatus(127)
	}
	return err
}

func encodePipeline(commands [][]string) (string, error) {
	if len(commands) == 0 || len(commands) > 16 {
		return "", errors.New("provide 1–16 commands")
	}
	for _, argv := range commands {
		if err := checkArgs(argv); err != nil {
			return "", err
		}
	}
	data, err := json.Marshal(commands)
	if err != nil || len(data) > 47000 {
		return "", errors.New("pipeline exceeds the argument limit")
	}
	return string(data), nil
}

func pipelineChild(args []string) error {
	var commands [][]string
	if len(args) != 1 || json.Unmarshal([]byte(args[0]), &commands) != nil {
		return errors.New("invalid pipeline")
	}
	if _, err := encodePipeline(commands); err != nil {
		return err
	}
	for i, argv := range commands {
		fmt.Fprintf(os.Stdout, "AgentRelay step %d\n", i+1)
		if err := commandChild(exec.Command(argv[0], argv[1:]...)); err != nil {
			return err
		}
	}
	return nil
}

func patchChild(args []string) error {
	if len(args) != 1 || len(args[0]) == 0 || len(args[0]) > 24000 {
		return errors.New("use a unified Git patch up to 24,000 bytes")
	}
	cmd := exec.Command("/usr/bin/git", "-c", "core.hooksPath=/dev/null", "apply", "--whitespace=nowarn", "-")
	cmd.Stdin = strings.NewReader(args[0])
	return commandChild(cmd)
}

type symbol struct {
	Name string `json:"name"`
	Kind string `json:"kind"`
	Path string `json:"path"`
	Line int    `json:"line"`
	End  int    `json:"end_line"`
}

func goSymbols(path, query string, data []byte) []symbol {
	var result []symbol
	fset := token.NewFileSet()
	source, _ := parser.ParseFile(fset, path, data, parser.SkipObjectResolution)
	if source == nil {
		return result
	}
	add := func(name, kind string, node ast.Node) {
		if strings.Contains(strings.ToLower(name), strings.ToLower(query)) {
			result = append(result, symbol{Name: name, Kind: kind, Path: path,
				Line: fset.Position(node.Pos()).Line, End: fset.Position(node.End()).Line})
		}
	}
	for _, decl := range source.Decls {
		switch d := decl.(type) {
		case *ast.FuncDecl:
			kind := "function"
			if d.Recv != nil {
				kind = "method"
			}
			add(d.Name.Name, kind, d)
		case *ast.GenDecl:
			for _, spec := range d.Specs {
				if t, ok := spec.(*ast.TypeSpec); ok {
					add(t.Name.Name, "type", t)
				}
			}
		}
	}
	return result
}

func syntaxSymbols(path, query string, data []byte, parser *sitter.Parser, language *sitter.Language, limit int) ([]symbol, bool) {
	results := make([]symbol, 0, limit)
	if err := parser.SetLanguage(language); err != nil {
		return results, true
	}
	tree := parser.Parse(data, nil)
	if tree == nil {
		return results, true
	}
	defer tree.Close()
	cursor := tree.Walk()
	defer cursor.Close()
	query = strings.ToLower(query)
	for {
		node := cursor.Node()
		kind := declarationKind(node)
		if kind != "" {
			if name := node.ChildByFieldName("name"); name != nil {
				text := name.Utf8Text(data)
				if len(text) <= 256 && strings.Contains(strings.ToLower(text), query) {
					if len(results) == limit {
						return results, true
					}
					results = append(results, symbol{Name: text, Kind: kind, Path: path,
						Line: int(node.StartPosition().Row) + 1, End: int(node.EndPosition().Row) + 1})
				}
			}
		}
		if cursor.GotoFirstChild() {
			continue
		}
		for !cursor.GotoNextSibling() {
			if !cursor.GotoParent() {
				return results, false
			}
		}
	}
}

func declarationKind(node *sitter.Node) string {
	switch node.Kind() {
	case "function_definition", "function_declaration", "generator_function_declaration":
		return "function"
	case "method_definition", "method_signature":
		return "method"
	case "class_definition", "class_declaration", "abstract_class_declaration":
		return "class"
	case "interface_declaration":
		return "interface"
	case "type_alias_declaration", "enum_declaration":
		return "type"
	case "variable_declarator":
		if value := node.ChildByFieldName("value"); value != nil {
			switch value.Kind() {
			case "arrow_function", "function_expression", "generator_function":
				return "function"
			case "class":
				return "class"
			}
		}
	}
	return ""
}

func syntaxLanguages() map[string]*sitter.Language {
	js := sitter.NewLanguage(javascript.Language())
	ts := sitter.NewLanguage(typescript.LanguageTypescript())
	return map[string]*sitter.Language{
		".py": sitter.NewLanguage(python.Language()), ".js": js, ".jsx": js, ".mjs": js, ".cjs": js,
		".ts": ts, ".mts": ts, ".cts": ts, ".tsx": sitter.NewLanguage(typescript.LanguageTSX()),
	}
}

func inspectChild(args []string) error {
	if len(args) != 1 || len(args[0]) > 120 || !validText([]byte(args[0])) {
		return errors.New("expected a symbol query of at most 120 bytes")
	}
	const maxFiles = 250
	const maxSymbols = 80
	manifests := map[string]bool{
		"package.json": true, "package-lock.json": true, "requirements.lock": true, "pyproject.toml": true,
		"Cargo.toml": true, "go.mod": true, "pom.xml": true, "build.gradle": true, "build.gradle.kts": true,
		"Makefile": true, "AGENTS.md": true, "CLAUDE.md": true, "Dockerfile": true,
	}
	result := struct {
		Files     []string       `json:"paths"`
		Manifests []string       `json:"manifests"`
		Locations []symbol       `json:"symbols"`
		Counts    map[string]int `json:"languages"`
		Truncated bool           `json:"partial"`
		Method    string         `json:"method"`
		Analysis  string         `json:"analysis"`
		Index     indexStats     `json:"index"`
	}{Files: []string{}, Manifests: []string{}, Locations: []symbol{}, Counts: make(map[string]int), Method: "Go AST and Tree-sitter",
		Analysis: "Declaration syntax ranges for Go, Python, JavaScript and TypeScript. Cross-file references require a language server or text search."}
	parser := sitter.NewParser()
	defer parser.Close()
	languages := syntaxLanguages()
	root, err := openDirectory(".")
	if err != nil {
		return err
	}
	defer root.Close()
	cache, _ := openDirectory("/analysis-cache")
	if cache != nil {
		defer cache.Close()
	}
	prior := loadIndex(cache)
	next := declarationIndex{Version: indexVersion, Files: make(map[string]indexedSource)}
	query := strings.ToLower(args[0])
	seen := 0
	err = filepath.WalkDir(".", func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		seen++
		if seen > 6000 {
			result.Truncated = true
			return fs.SkipAll
		}
		if path != "." && (strings.HasPrefix(entry.Name(), ".") || restricted(entry.Name())) {
			if entry.IsDir() {
				return fs.SkipDir
			}
			return nil
		}
		if !entry.Type().IsRegular() {
			return nil
		}
		if len(result.Files) == maxFiles {
			result.Truncated = true
			return fs.SkipAll
		}
		result.Files = append(result.Files, path)
		if len(result.Manifests) < 40 && manifests[entry.Name()] {
			result.Manifests = append(result.Manifests, path)
		}
		ext := filepath.Ext(path)
		switch ext {
		case ".go", ".js", ".jsx", ".cjs", ".mjs", ".ts", ".cts", ".mts", ".tsx", ".py", ".rs", ".java", ".c", ".cpp", ".sh":
			result.Counts[ext[1:]]++
		}
		language := languages[ext]
		if ext != ".go" && language == nil {
			return nil
		}
		data, _, err := readIn(root, path, maxText)
		if err != nil || !validText(data) {
			result.Truncated = true
			return nil
		}
		hash := digest(data)
		current := prior.Files[path]
		if current.Digest == hash {
			result.Index.Reused++
		} else {
			current = indexedSource{Digest: hash}
			if ext == ".go" {
				symbols := goSymbols(path, "", data)
				current.Partial = len(symbols) > symbolsPerFile
				current.Symbols = symbols[:min(len(symbols), symbolsPerFile)]
			} else {
				current.Symbols, current.Partial = syntaxSymbols(path, "", data, parser, language, symbolsPerFile)
			}
			result.Index.Parsed++
		}
		next.Files[path] = current
		result.Truncated = result.Truncated || current.Partial
		for _, sym := range current.Symbols {
			if !strings.Contains(strings.ToLower(sym.Name), query) {
				continue
			}
			if len(result.Locations) == maxSymbols {
				result.Truncated = true
				break
			}
			result.Locations = append(result.Locations, sym)
		}
		return nil
	})
	if err != nil {
		return fmt.Errorf("inspect workspace: %w", err)
	}
	result.Index.Persistent = prior.Version == indexVersion && result.Index.Parsed == 0 && len(prior.Files) == len(next.Files)
	if !result.Index.Persistent {
		result.Index.Persistent = saveIndex(cache, next)
	}
	return json.NewEncoder(os.Stdout).Encode(result)
}
