#!/usr/bin/env python3
"""Local optical music recognition companion for No Limits SATB Studio."""
from __future__ import annotations
import argparse, hmac, json, os, re, shutil, subprocess, tempfile, threading, zipfile
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent
MAX_FILE = 180 * 1024 * 1024
MAX_XML = 75 * 1024 * 1024
VALID_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
BUSY = threading.Lock()

def find_audiveris(custom):
    if custom:
        return str(Path(custom).expanduser().resolve()) if Path(custom).expanduser().is_file() else shutil.which(custom)
    return (shutil.which("Audiveris") or shutil.which("audiveris") or
            next((str(p) for p in (Path("/opt/audiveris/bin/Audiveris"),
                Path("/Applications/Audiveris.app/Contents/MacOS/Audiveris"),
                Path.home() / "audiveris/bin/Audiveris",
                *(Path(os.environ.get(k, "C:/Program Files")) / "Audiveris" / "Audiveris.exe" for k in ("ProgramFiles","ProgramFiles(x86)")),
                *(Path(os.environ.get(k, "C:/Program Files")) / "Audiveris" / "bin" / "Audiveris.exe" for k in ("ProgramFiles","ProgramFiles(x86)"))) if p.is_file()), None))

def read_mxl(path):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        rootfile = None
        if "META-INF/container.xml" in names:
            c = ET.fromstring(z.read("META-INF/container.xml"))
            for node in c.iter():
                if node.tag.split("}")[-1] == "rootfile":
                    rootfile = node.get("full-path")
                    if rootfile:
                        break
        if not rootfile:
            rootfile = next((n for n in names if n.lower().endswith((".xml", ".musicxml")) and not n.startswith("META-INF/")), None)
        if not rootfile or z.getinfo(rootfile).file_size > MAX_XML:
            raise ValueError("No readable MusicXML in the recognized score.")
        return z.read(rootfile).decode("utf-8-sig")

def select_pages(path, spec, dest):
    if not spec:
        return path
    if path.suffix.lower() != ".pdf":
        raise ValueError("Page ranges apply only to PDFs.")
    try:
        import fitz
    except ImportError:
        raise ValueError("To select PDF pages, install PyMuPDF: python -m pip install pymupdf.") from None
    indexes=[]
    with fitz.open(path) as doc:
        for chunk in spec.split(","):
            match=re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*",chunk)
            if not match:
                raise ValueError("Use page numbers or ranges, such as 1-2,4.")
            first=int(match[1]); last=int(match[2] or first)
            if not 1 <= first <= last <= len(doc):
                raise ValueError(f"Page range is outside the PDF (1 to {len(doc)}).")
            indexes.extend(range(first-1,last))
        if len(indexes)>20:
            raise ValueError("Select no more than 20 pages at a time.")
        with fitz.open() as sub:
            for index in indexes:
                sub.insert_pdf(doc,from_page=index,to_page=index)
            sub.save(dest)
    return dest

def recognize(data, filename, pages, program, timeout):
    ext=Path(filename).suffix.lower()
    if ext not in VALID_EXT:
        raise ValueError("Unsupported scan type.")
    if not program:
        raise ValueError("Audiveris not found. Install it and start the companion with --audiveris PATH.")
    with tempfile.TemporaryDirectory(prefix="satb-studio-") as td:
        root=Path(td); inp=root/("score"+ext); out=root/"output";out.mkdir()
        inp.write_bytes(data)
        del data
        inp=select_pages(inp,pages,root/"selected.pdf")
        env=os.environ.copy()
        env.setdefault("JAVA_TOOL_OPTIONS", "-Xmx2048m -XX:ActiveProcessorCount=4")
        if not env.get("TESSDATA_PREFIX"):
            for candidate in ("/usr/share/tesseract-ocr/5/tessdata","/usr/share/tesseract-ocr/4.00/tessdata"):
                if Path(candidate).is_dir():
                    env["TESSDATA_PREFIX"]=candidate;break
        cmd=[program,"-batch","-transcribe","-export","-output",str(out),"--",str(inp)]
        try:
            completed=subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True,
                                     errors="replace", timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            raise ValueError("Recognition timed out. Try one or two pages at a time.") from None
        scores=[]
        for f in sorted(out.rglob("*")):
            try:
                if f.suffix.lower()==".mxl":
                    xml=read_mxl(f)
                elif f.suffix.lower() in {".musicxml",".xml"} and f.stat().st_size<=MAX_XML:
                    xml=f.read_text(encoding="utf-8-sig")
                else:
                    continue
                if not re.search(r"<(?:\w+:)?score-(?:partwise|timewise)\b",xml):
                    continue
                scores.append({"name":Path(filename).stem+" / "+f.stem,"xml":xml})
            except (ValueError,UnicodeError,KeyError,zipfile.BadZipFile,ET.ParseError):
                continue
        if not scores:
            details=(completed.stderr or completed.stdout or "")[-1500:].strip() if not os.environ.get("OMR_ACCESS_TOKEN") else ""
            raise ValueError("No MusicXML recognized. Check the scan and Audiveris installation."+
                             (" Audiveris: "+details if details else ""))
        return {"scores":scores,
                "warnings":["Optical recognition is approximate. Verify notes, rhythm and voice assignments."]}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audiveris", default=os.environ.get("AUDIVERIS_CMD"), help="Path to Audiveris executable or launcher")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT","8765")))
    parser.add_argument("--host", default=os.environ.get("OMR_HOST","127.0.0.1"))
    parser.add_argument("--timeout", type=int, default=600)
    args=parser.parse_args()
    program=find_audiveris(args.audiveris)
    remote=args.host not in {"127.0.0.1","localhost","::1"}
    token=os.environ.get("OMR_ACCESS_TOKEN","")
    origins={x.strip().rstrip("/") for x in os.environ.get("OMR_ALLOWED_ORIGINS","").split(",") if x.strip()}
    origins.update({f"http://127.0.0.1:{args.port}",f"http://localhost:{args.port}"})
    if remote and len(token)<24:
        parser.error("A hosted engine needs a private OMR_ACCESS_TOKEN of at least 24 characters.")
    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body, content_type="application/json; charset=utf-8"):
            if isinstance(body,dict):
                body=json.dumps(body,ensure_ascii=False).encode("utf-8")
            self.send_response(code);self.send_header("Content-Type",content_type)
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            origin=self.headers.get("Origin")
            if origin and self.trusted():
                self.send_header("Access-Control-Allow-Origin",origin)
                self.send_header("Vary","Origin")
            self.end_headers();self.wfile.write(body)
        def trusted(self):
            host=self.headers.get("Host","").lower()
            origin=self.headers.get("Origin")
            if remote:
                return origin is None or origin in origins or origin == "https://"+host
            return host in {f"127.0.0.1:{args.port}",f"localhost:{args.port}"} and (origin is None or origin in origins)
        def authenticated(self):
            return not token or hmac.compare_digest(self.headers.get("Authorization","").encode(),("Bearer "+token).encode())
        def do_GET(self):
            if not self.trusted():
                self.reply(403,{"error":"Use the local companion address."});return
            if self.path in {"/","/index.html"}:
                self.reply(200,(ROOT/"index.html").read_bytes(),"text/html; charset=utf-8")
            elif self.path=="/api/health":
                if not self.authenticated():
                    self.reply(401,{"error":"Enter the engine access code."});return
                self.reply(200,{"ready":bool(program),"audiveris_found":bool(program)})
            else:
                self.reply(404,{"error":"Not found."})
        def do_OPTIONS(self):
            if not self.trusted():
                self.reply(403,{"error":"Use the local companion address."});return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin",self.headers.get("Origin") or f"http://127.0.0.1:{args.port}")
            self.send_header("Access-Control-Allow-Methods","POST, GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers","Content-Type, X-Filename, X-Pages, Authorization")
            self.send_header("Vary","Origin");self.end_headers()
        def do_POST(self):
            if self.path!="/api/recognize":
                self.reply(404,{"error":"Not found."});return
            if not self.trusted():
                self.reply(403,{"error":"Open SATB Studio at the local companion address."});return
            if not self.authenticated():
                self.reply(401,{"error":"Invalid or missing engine access code."});return
            self.connection.settimeout(60)
            try:
                length=int(self.headers.get("Content-Length","0"))
                if not 0<length<=MAX_FILE:
                    raise ValueError("Upload must be between 1 byte and 180 MB.")
            except ValueError as err:
                self.reply(400,{"error":str(err)});return
            if not BUSY.acquire(blocking=False):
                self.reply(429,{"error":"Recognition is already running. Try again after it finishes."});return
            try:
                data=self.rfile.read(length)
                if len(data)!=length:
                    raise ValueError("Incomplete upload.")
                filename=unquote(self.headers.get("X-Filename","score.pdf"))
                result=recognize(data,filename,self.headers.get("X-Pages",""),program,args.timeout)
                self.reply(200,result)
            except (ValueError,OSError) as err:
                self.reply(400,{"error":str(err)})
            except Exception as err:
                self.reply(500,{"error":"Recognition failed. Check the engine logs."})
            finally:
                BUSY.release()
    print(f"SATB Studio: http://127.0.0.1:{args.port}",flush=True)
    print("Audiveris: "+(program or "not found (install it to recognize scans)"),flush=True)
    print("Press Ctrl+C to stop. Uploaded files are processed in temporary local folders.",flush=True)
    try:
        ThreadingHTTPServer((args.host,args.port),Handler).serve_forever()
    except KeyboardInterrupt:
        pass

if __name__=="__main__":
    main()
