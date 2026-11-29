import ast,hashlib,json,os,re,shutil,stat,subprocess,tempfile,threading,unittest
from pathlib import Path
source=ast.parse(Path("server.py").read_text())
names={"rust_copy_tree","rust_index_path","rust_stage_cached_dependencies"}
ns=dict(globals(),allowed=lambda name: name not in {".git","credentials.toml"},ENV={},RUST_PUBLIC_GIT=set())
exec(compile(ast.Module(body=[n for n in source.body if isinstance(n,ast.FunctionDef) and n.name in names],type_ignores=[]),"server.py","exec"),ns)
class RustStageTest(unittest.TestCase):
 def test_copy_and_external_link(self):
  with tempfile.TemporaryDirectory() as tmp:
   r=Path(tmp);src=r/"src";src.mkdir();(src/"rustc").write_bytes(b"rust");(src/"alias").symlink_to("rustc");(src/"credentials.toml").write_text("secret")
   ns["rust_copy_tree"](src,r/"out",[0,0]);self.assertEqual((r/"out/alias").read_bytes(),b"rust");self.assertFalse((r/"out/credentials.toml").exists())
   (src/"outside").symlink_to("/etc/passwd")
   with self.assertRaises(ValueError):ns["rust_copy_tree"](src,r/"other",[0,0])
 def test_registry_pin(self):
  with tempfile.TemporaryDirectory() as tmp:
   r=Path(tmp);cache=r/"cargo";target=r/"out";target.mkdir()
   index="index.crates.io-1234567890abcdef";crate=cache/"registry/cache"/index/"sample-1.0.0.crate";crate.parent.mkdir(parents=True);crate.write_bytes(b"package")
   meta=cache/"registry/index"/index/".cache/sa/mp/sample";meta.parent.mkdir(parents=True);meta.write_bytes(b"index")
   lock='[[package]]\nname="sample"\nversion="1.0.0"\nsource="registry+https://github.com/rust-lang/crates.io-index"\nchecksum="'+hashlib.sha256(b"package").hexdigest()+'"\n'
   result=ns["rust_stage_cached_dependencies"](lock,cache,target);self.assertEqual(result["cached_registry_packages"],1);self.assertEqual(result["missing"],[])
   crate.write_bytes(b"tampered");other=r/"other";other.mkdir();result=ns["rust_stage_cached_dependencies"](lock,cache,other);self.assertEqual(result["missing"],["sample@1.0.0"]);self.assertFalse((other/"registry/cache"/index/crate.name).exists())
 def test_git_and_private_registry_denied(self):
  with tempfile.TemporaryDirectory() as tmp:
   r=Path(tmp);out=r/"out";out.mkdir()
   for source in ("git+https://github.com/private/repo?rev="+"a"*40+"#"+"a"*40,"registry+https://example.com"):
    with self.assertRaises(ValueError):ns["rust_stage_cached_dependencies"]('[[package]]\nname="x"\nversion="1.0.0"\nsource="'+source+'"\n',r,out)
if __name__=="__main__":unittest.main()
