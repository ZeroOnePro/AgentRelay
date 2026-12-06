package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"unicode/utf16"

	"golang.org/x/sys/unix"
)

const navigationRoot = "/work"
const navigationLimit = 80

type navigationInput struct {
	Path   string `json:"path"`
	Line   int    `json:"line"`
	Column int    `json:"column"`
	Mode   string `json:"mode"`
}

func navigationPath(path string) (string, error) {
	clean, err := projectPath(path)
	if err != nil || clean == "." || filepath.Ext(clean) != ".go" {
		return "", errors.New("expected a project-relative Go file")
	}
	for _, part := range strings.Split(clean, "/") {
		if strings.HasPrefix(part, ".") || restricted(part) {
			return "", errors.New("restricted navigation path")
		}
	}
	return clean, nil
}

func (query *navigationInput) validate() error {
	path, err := navigationPath(query.Path)
	if err != nil {
		return err
	}
	query.Path = path
	if query.Line < 1 || query.Line > maxText || query.Column < 1 || query.Column > maxText {
		return errors.New("expected 1-based line and UTF-16 column")
	}
	switch query.Mode {
	case "definition", "references", "incoming_calls", "outgoing_calls":
		return nil
	default:
		return errors.New("choose definition, references, incoming_calls or outgoing_calls")
	}
}

type lspPosition struct {
	Line   int `json:"line"`
	Column int `json:"character"`
}

type lspRange struct {
	Start lspPosition `json:"start"`
	End   lspPosition `json:"end"`
}

type lspLocation struct {
	URI         string   `json:"uri"`
	Range       lspRange `json:"range"`
	TargetURI   string   `json:"targetUri"`
	TargetRange lspRange `json:"targetSelectionRange"`
}

type lspCallItem struct {
	URI       string   `json:"uri"`
	Name      string   `json:"name"`
	Selection lspRange `json:"selectionRange"`
}

type navigationLocation struct {
	Path      string `json:"path"`
	Line      int    `json:"line"`
	Column    int    `json:"column"`
	EndLine   int    `json:"end_line"`
	EndColumn int    `json:"end_column"`
}

type navigationCall struct {
	Name   string               `json:"name"`
	Symbol navigationLocation   `json:"symbol"`
	Sites  []navigationLocation `json:"sites"`
}

type navigationResult struct {
	Mode      string               `json:"mode"`
	Method    string               `json:"method"`
	Locations []navigationLocation `json:"locations"`
	Calls     []navigationCall     `json:"calls"`
	Partial   bool                 `json:"partial"`
}

func workspaceURI(path string) string { return (&url.URL{Scheme: "file", Path: path}).String() }

func scopedLocation(root *os.File, raw string, span lspRange) (navigationLocation, bool) {
	uri, err := url.Parse(raw)
	if err != nil || uri.Scheme != "file" || uri.Host != "" || uri.RawQuery != "" || uri.Fragment != "" {
		return navigationLocation{}, false
	}
	local, ok := strings.CutPrefix(uri.Path, navigationRoot+"/")
	if !ok {
		return navigationLocation{}, false
	}
	path, err := navigationPath(local)
	if err != nil || path != local {
		return navigationLocation{}, false
	}
	file, err := openInside(root, path, unix.O_RDONLY|unix.O_NONBLOCK)
	if err != nil {
		return navigationLocation{}, false
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Sys().(*syscall.Stat_t).Nlink != 1 {
		return navigationLocation{}, false
	}
	if min(span.Start.Line, span.Start.Column, span.End.Line, span.End.Column) < 0 ||
		max(span.Start.Line, span.Start.Column, span.End.Line, span.End.Column) > maxText {
		return navigationLocation{}, false
	}
	return navigationLocation{Path: path, Line: span.Start.Line + 1, Column: span.Start.Column + 1,
		EndLine: span.End.Line + 1, EndColumn: span.End.Column + 1}, true
}

type lspConnection struct {
	reader *bufio.Reader
	writer io.Writer
	nextID int
}

func (c *lspConnection) send(payload map[string]any) error {
	payload["jsonrpc"] = "2.0"
	data, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	_, err = fmt.Fprintf(c.writer, "Content-Length: %d\r\n\r\n%s", len(data), data)
	return err
}

func (c *lspConnection) receive() ([]byte, error) {
	const maxFrame = 1 << 20
	size := -1
	for i := 0; i < 16; i++ {
		line, err := c.reader.ReadSlice('\n')
		if err != nil {
			return nil, err
		}
		header := strings.TrimSuffix(string(line), "\r\n")
		if header == "" {
			if size < 1 || size > maxFrame {
				return nil, errors.New("invalid language server response size")
			}
			message := make([]byte, size)
			_, err := io.ReadFull(c.reader, message)
			return message, err
		}
		name, value, ok := strings.Cut(header, ":")
		if !ok {
			return nil, errors.New("invalid language server message header")
		}
		if strings.EqualFold(name, "Content-Length") {
			if size >= 0 {
				return nil, errors.New("duplicate language server content length")
			}
			size, err = strconv.Atoi(strings.TrimSpace(value))
			if err != nil || size < 1 || size > maxFrame {
				return nil, errors.New("invalid language server response size")
			}
		}
	}
	return nil, errors.New("language server sent too many headers")
}

func (c *lspConnection) notify(method string, params any) error {
	return c.send(map[string]any{"method": method, "params": params})
}

func (c *lspConnection) call(method string, params any, result any) error {
	c.nextID++
	id := c.nextID
	if err := c.send(map[string]any{"id": id, "method": method, "params": params}); err != nil {
		return err
	}
	for i := 0; i < 128; i++ {
		data, err := c.receive()
		if err != nil {
			return err
		}
		var msg struct {
			ID     json.RawMessage `json:"id"`
			Method string          `json:"method"`
			Result json.RawMessage `json:"result"`
			Error  *struct {
				Code int `json:"code"`
			} `json:"error"`
		}
		if err := json.Unmarshal(data, &msg); err != nil {
			return errors.New("invalid language server message")
		}
		if msg.Method != "" {
			if len(msg.ID) > 0 {
				err := c.send(map[string]any{"id": msg.ID, "error": map[string]any{"code": -32601, "message": "client method unavailable"}})
				if err != nil {
					return err
				}
			}
			continue
		}
		if string(msg.ID) != strconv.Itoa(id) {
			continue
		}
		if msg.Error != nil {
			return fmt.Errorf("Go language server could not resolve %s (code %d)", method, msg.Error.Code)
		}
		return json.Unmarshal(msg.Result, result)
	}
	return errors.New("language server did not answer the request")
}

func validPosition(data []byte, query navigationInput) bool {
	source := string(data)
	for line := 1; line < query.Line; line++ {
		_, remaining, ok := strings.Cut(source, "\n")
		if !ok {
			return false
		}
		source = remaining
	}
	line, _, _ := strings.Cut(source, "\n")
	column := query.Column - 1
	for _, char := range strings.TrimSuffix(line, "\r") {
		if column == 0 {
			return true
		}
		width := utf16.RuneLen(char)
		column -= width
		if column < 0 {
			return false
		}
	}
	return column == 0
}

func navigationChild(args []string) error {
	var query navigationInput
	if len(args) != 1 || json.Unmarshal([]byte(args[0]), &query) != nil {
		return errors.New("invalid navigation query")
	}
	if err := query.validate(); err != nil {
		return err
	}
	root, err := openDirectory(navigationRoot)
	if err != nil {
		return err
	}
	defer root.Close()
	data, _, err := readIn(root, query.Path, maxText)
	if err != nil || !validText(data) || !validPosition(data, query) {
		return errors.New("Go file is unavailable or position is invalid")
	}
	cmd := exec.Command("/lsp/gopls", "serve")
	cmd.Dir = navigationRoot
	cmd.Env = []string{"PATH=/lsp/go/bin:/usr/bin:/bin", "GOROOT=/lsp/go", "HOME=/tmp",
		"GOCACHE=/tmp/build-cache", "GOPATH=/tmp/gopath", "GOPROXY=off", "GOSUMDB=off",
		"GOTOOLCHAIN=local", "GOTELEMETRY=off", "GOVCS=*:off", "CGO_ENABLED=0", "LANG=C.UTF-8"}
	write, err := cmd.StdinPipe()
	if err != nil {
		return err
	}
	defer write.Close()
	read, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	defer read.Close()
	if err := cmd.Start(); err != nil {
		return errors.New("could not start configured Go language server")
	}
	defer func() { _ = cmd.Process.Kill(); _ = cmd.Wait() }()
	conn := &lspConnection{reader: bufio.NewReader(read), writer: write}
	folder := workspaceURI(navigationRoot)
	file := workspaceURI(filepath.Join(navigationRoot, query.Path))
	var init struct {
		Capabilities struct {
			Encoding string `json:"positionEncoding"`
		} `json:"capabilities"`
	}
	err = conn.call("initialize", map[string]any{
		"processId": nil, "rootUri": folder, "workspaceFolders": []map[string]string{{"uri": folder, "name": "workspace"}},
		"capabilities": map[string]any{"general": map[string]any{"positionEncodings": []string{"utf-16"}}},
	}, &init)
	if err != nil {
		return err
	}
	if init.Capabilities.Encoding != "" && init.Capabilities.Encoding != "utf-16" {
		return errors.New("Go language server returned an unsupported position encoding")
	}
	if err = conn.notify("initialized", struct{}{}); err != nil {
		return err
	}
	if err = conn.notify("textDocument/didOpen", map[string]any{"textDocument": map[string]any{
		"uri": file, "languageId": "go", "text": string(data), "version": 1,
	}}); err != nil {
		return err
	}
	params := map[string]any{"textDocument": map[string]string{"uri": file},
		"position": lspPosition{Line: query.Line - 1, Column: query.Column - 1}}
	result := navigationResult{Mode: query.Mode, Method: "gopls", Locations: []navigationLocation{}, Calls: []navigationCall{}}
	switch query.Mode {
	case "definition", "references":
		err = navigateLocations(conn, root, params, &result)
	default:
		err = navigateCalls(conn, root, params, &result)
	}
	if err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(result)
}

func navigateLocations(c *lspConnection, root *os.File, params map[string]any, result *navigationResult) error {
	if result.Mode == "references" {
		params["context"] = map[string]bool{"includeDeclaration": true}
	}
	var raw json.RawMessage
	if err := c.call("textDocument/"+result.Mode, params, &raw); err != nil {
		return err
	}
	var locations []lspLocation
	if len(raw) > 0 && raw[0] == '{' {
		locations = make([]lspLocation, 1)
		if err := json.Unmarshal(raw, &locations[0]); err != nil {
			return err
		}
	} else if err := json.Unmarshal(raw, &locations); err != nil {
		return err
	}
	for _, item := range locations {
		if len(result.Locations) == navigationLimit {
			result.Partial = true
			break
		}
		uri, span := item.URI, item.Range
		if uri == "" {
			uri, span = item.TargetURI, item.TargetRange
		}
		if location, ok := scopedLocation(root, uri, span); ok {
			result.Locations = append(result.Locations, location)
		} else {
			result.Partial = true
		}
	}
	return nil
}

func navigateCalls(c *lspConnection, root *os.File, params map[string]any, result *navigationResult) error {
	var items []json.RawMessage
	if err := c.call("textDocument/prepareCallHierarchy", params, &items); err != nil {
		return err
	}
	incoming := result.Mode == "incoming_calls"
	method := "callHierarchy/outgoingCalls"
	if incoming {
		method = "callHierarchy/incomingCalls"
	}
	for i, item := range items {
		if i == 8 || len(result.Calls) >= navigationLimit {
			result.Partial = true
			break
		}
		var source lspCallItem
		if err := json.Unmarshal(item, &source); err != nil {
			return err
		}
		if _, ok := scopedLocation(root, source.URI, source.Selection); !ok {
			result.Partial = true
			continue
		}
		var calls []struct {
			From, To lspCallItem
			Ranges   []lspRange `json:"fromRanges"`
		}
		if err := c.call(method, map[string]any{"item": item}, &calls); err != nil {
			return err
		}
		for _, call := range calls {
			if len(result.Calls) == navigationLimit {
				result.Partial = true
				break
			}
			symbol, callURI := call.To, source.URI
			if incoming {
				symbol, callURI = call.From, call.From.URI
			}
			if location, ok := scopedLocation(root, symbol.URI, symbol.Selection); ok && len(symbol.Name) <= 256 {
				entry := navigationCall{Name: symbol.Name, Symbol: location, Sites: []navigationLocation{}}
				for i, span := range call.Ranges {
					if i == 16 {
						result.Partial = true
						break
					}
					if site, ok := scopedLocation(root, callURI, span); ok {
						entry.Sites = append(entry.Sites, site)
					}
				}
				result.Calls = append(result.Calls, entry)
			} else {
				result.Partial = true
			}
		}
	}
	return nil
}
