"""Pack adjacent board assets without changing script order or the operator pages."""
from hashlib import sha256
import re

_JS=r'<script src="((?:architecture|ui)/[\w.-]+\.js)\?[^"]+"></script>'
_CSS=r'<link rel="stylesheet" href="(ui/[\w.-]+\.css)\?[^"]+" ?/?>'
# Classic scripts that inspect their element or act as release probes stay standalone.
_SEPARATE={"architecture/milestone-console.js","architecture/game-center-contract.js",
           "architecture/key-info-current-v520.js"}


def pack(html,out):
    def combine(pattern,ext,text):
        def one(group):
            result=[]
            pending=[]
            def flush():
                if not pending:
                    return
                if len(pending)==1:
                    result.append(pending[0][0])
                else:
                    contents=[]
                    for _,path,body in pending:
                        contents.append("/* "+path+" */")
                        if ext=="js":
                            # Isolated IIFEs retain their own strict mode. Report a
                            # failing module without suppressing later startup code.
                            contents.extend(["try {",body,"\n} catch (error) {",
                                "if (window.reportError) window.reportError(error);",
                                "else setTimeout(() => { throw error; }, 0);\n}"])
                        else:
                            contents.append(body)
                    data=("\n".join(contents)+"\n").encode()
                    path=("ui/" if ext=="css" else "")+"board-"+sha256(data).hexdigest()[:16]+"."+ext
                    (out/path).write_bytes(data)
                    result.append(f'<script src="{path}"></script>' if ext=="js" else
                                  f'<link rel="stylesheet" href="{path}">')
                pending.clear()

            for item in re.finditer(pattern,group[0]):
                path=item[1]
                body=(out/path).read_text(encoding="utf-8")
                if ext=="js":
                    first=re.sub(r"^(?:\s+|/\*.*?\*/|//[^\n]*\n)+","",body,flags=re.S)
                    separate=(path in _SEPARATE or "document.currentScript" in body or
                              not first.startswith(("((", "(function", "(async")))
                else:
                    separate="@import" in body or "@charset" in body
                if separate:
                    flush()
                    result.append(item[0])
                else:
                    pending.append((item[0],path,body))
            flush()
            return "\n".join(result)
        return re.sub(r"(?:"+pattern+r"\s*){2,}",lambda m:one(m)+"\n",text)
    return combine(_CSS,"css",combine(_JS,"js",html))
