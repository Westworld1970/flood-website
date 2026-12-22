#!/usr/bin/env python3
"""no-secret-args: fail when a script passes a secret as a command argument.

    python3 check.py [--exclude PATH ...] [PATH ...]      (default: the current folder)

Every process running as a user can read the command lines of that user's other processes
(`ps -axww`). On 22 Dec 2026 a Vercel key leaked that way. This finds the pattern in shell scripts,
GitHub workflows and actions, launchd plists, package.json and JS/TS/Python code that starts commands.

Do this instead:
  curl      printf 'Authorization: Bearer %s\\n' "$T" > "$HDR" (0600 file, deleted by a trap); curl -H @"$HDR"
  git push  GIT_ASKPASS or a credential helper that reads the token from a file
  CLIs      their file or stdin option (vercel --global-config, gh/wrangler secret put on stdin)
bash's builtin printf starts no process, so it is safe. `env NAME=value cmd` is not: use export in a subshell.

A real exception needs a reason, on the line or the line above:  no-secret-args: allow (<why>)

Prints file:line and the rule, never the line itself. Exit 0 = clean, 1 = found, 2 = could not run.
Source: ewan-intelligence tools/no-secret-args. Other repos hold a copy in .github/no-secret-args/;
change it here, then run rollout.py. Standard library only.
"""
import os, plistlib, re, sys
from collections import namedtuple

Finding = namedtuple("Finding", "line rule")

SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "dist", "build", ".next", ".vercel", ".wrangler", "vendor",
             "Pods", "DerivedData", "__pycache__", ".open-next", "coverage", "site-packages", "playwright-report"}
SHELL_EXT = {".sh", ".bash", ".zsh", ".command", ".yml", ".yaml"}
CODE_EXT = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".py", ".rb"}
MAX_BYTES = 2_000_000

EXP = r"(?:(?<!\\)\$(?:\{\{|\{(?![A-Za-z_]\w*:?\+)|\(|[A-Za-z_0-9@*]))"            # an expansion: $X ${X} $(..) ${{ .. }}
SECRET_WORD = r"(?:TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|API_?KEY|ADMIN_?KEY|PRIVATE_?KEY|SITE_?KEY|ACCESS_?KEY|CREDENTIALS?)"
# A variable that holds a secret: the name ENDS in a secret word (TOKEN_FILE, KEY_ID, KEYCHAIN_PATH do not).
SECRET_VAR = (r"(?:(?<!\\)\$\{?(?:[A-Za-z0-9_]*_)?" + SECRET_WORD + r"(?:_[A-Z0-9])?(?![A-Za-z0-9_])(?!:?\+)"
              r"|\$\{\{\s*secrets\.\w+)")
KC = r"\$\(\s*(?:/usr/bin/)?(?:security\s+find-generic-password|kc|K)\b"
SENS_HEADER = r"(?:proxy-)?authorization|cookie|private-token|(?:x-)?api-?key|x-[\w-]*(?:key|token|secret|auth)[\w-]*|[\w-]+-(?:token|secret|api-key)"
FLAG = r"token|password|passwd|passphrase|api-?key|secret|access-token|auth-token|client-secret|secret-key|refresh-token|bearer"
Q = r"[\"'\\]*"
I = re.I

RULES = [(n, re.compile(p, f)) for n, p, f in [
    ("curl-header", rf"(?:^|[\s\"'+\-(])(?:-H|--header)[=\s]*{Q}(?:{SENS_HEADER})\s*:[^\n]*?{EXP}", I),
    ("curl-header", rf"(?:^|\s)(?:-H|--header)[=\s]*(\"[^\"]*|'[^']*)(?:{SECRET_VAR}|{KC})", 0),
    ("curl-user", rf"\bcurl\b.*\s(?:-u|--user|--proxy-user)[=\s]*{Q}[^\s\"']*:{Q}{EXP}", 0),
    ("curl-user", rf"\bcurl\b.*\s(?:-u|--user|--proxy-user)[=\s]*{Q}{EXP}[^\s\"']*{Q}(?:\s|$)", 0),
    ("curl-data", rf"\bcurl\b.*\s(?:-d|--data[a-z-]*|-F|--form(?:-string)?|--json)[=\s]*(?:\"[^\"]*|'[^']*|[^\s\"']*)(?:{SECRET_VAR}|{KC})", 0),
    ("url-secret", rf"\b[a-z][a-z0-9+.]*://[^\s/\"'@]*(?:(?<!\\)\$\{{\{{[^}}\n]*\}}\}}|{EXP})[^\s/\"'@]*@", 0),
    ("url-secret", rf"\bhttps?://[^\s\"']*[?&](?:key|api_?key|token|access_token|auth|secret|client_secret|sig|signature)={EXP}", I),
    ("token-flag", rf"(?:^|\s)--(?:{FLAG})(?:=|\s+){Q}{EXP}", I),
    ("token-flag", rf"\bvercel\b.*\s-t[=\s]+{Q}{EXP}", 0),
    ("token-flag", rf"\bdocker\s+login\b.*\s-p[=\s]*{Q}{EXP}", 0),
    ("token-flag", rf"\bgh\s+secret\s+set\b.*\s(?:-b|--body)[=\s]*{Q}{EXP}", 0),
    ("token-flag", rf"(?:^|\s)-pass(?:in|out)?\s+{Q}pass:{Q}{EXP}", 0),
    ("token-flag", rf"\bsecurity\s+(?:add-(?:generic|internet)-password\b.*\s-w|(?:unlock|create|import|set-key-partition-list|set-keychain-password)\S*\b.*\s-[pPk])\s*{Q}{EXP}(?!HOME|KEYCHAIN|RUNNER_TEMP|\{{?RUNNER_TEMP)", 0),
    ("token-flag", rf"\bdscl\b.*\s-passwd\s+\S+\s+{Q}{EXP}", 0),
    ("token-flag", rf"\bsshpass\s+-p\s*{Q}{EXP}", 0),
    ("token-flag", rf"extraheader[=\s]*{Q}[^\n]*{EXP}", I),
    ("token-flag", rf"_authToken[=\s]+{Q}{EXP}", 0),
    ("env-prefix", rf"(?:^|[\s;(|&/])(?:env|sudo)\s(?:[^|;&]*\s)?(?:\w*_)?{SECRET_WORD}=(?:{Q})(?:{EXP}|\$\(|`)", 0),
]]
# `cmd ... "$SOME_TOKEN"`: checked per simple command, so tests and builtins on the same line do not match.
EXTERNAL = re.compile(r"^(?:\w+=(?:\"[^\"]*\"|'[^']*'|\S*)\s+)*(?:command\s+|exec\s+|nohup\s+|time\s+|npx\s+(?:-\S+\s+)*)?"
                      r"(?:/\S+/)?(?:python3?|node|jq|openssl|sed|awk|grep|git|gh|ssh|scp|rclone|aws|psql|mysql|osascript|xcrun|"
                      r"perl|ruby|age|zip|7z|unzip|wrangler|firebase|gcloud|gsutil|supabase|stripe|deno|bun|tsx|curl|wget|steamcmd|expect)\b")
SECRET_ARG = re.compile(rf"(?:^|[\s\"'=:]){SECRET_VAR}")
LITERAL = re.compile(r"(?:sk-ant-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|cfat_[A-Za-z0-9_-]{30,}|"
                     r"vc[pka]_[A-Za-z0-9]{20,}|xox[abp]-[A-Za-z0-9-]{20,}|sk_live_[A-Za-z0-9]{20,}|tk_[a-z0-9]{29}\b|"
                     r"AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9][A-Za-z0-9_.-]{31,})")
CODE_RULES = [(n, re.compile(p, f)) for n, p, f in [
    ("curl-header", rf"[\"'`](?:-H|--header)[\"'`]\s*,\s*[fbr]?[\"'`](?:{SENS_HEADER})\s*:[^\n]*?(?:\$\{{|\{{|[\"'`]\s*\+)", I),
    ("token-flag", rf"[\"'`]--(?:{FLAG})[\"'`]\s*,\s*(?![\"'`\]])[\w$(]", I),
    ("curl-header", rf"\bcurl\b[^\n]*(?:-H|--header)[=\s]*{Q}(?:{SENS_HEADER})\s*:[^\n]*?(?:\$\{{|\{{\w)", I),
    ("url-secret", r"\bgit\b[^\n]*https://[^\s/\"'`@]*(?:\$\{|\{\w)[^\s/\"'`@]*@", 0),
]]
ALLOW = re.compile(r"no-secret-args:\s*allow\s*\(\s*\S[^)]*\)")


def split_commands(s):
    """Rough split of one logical line into simple commands, honouring quotes and $( )."""
    out, cur, stack, i = [], "", [], 0       # stack: '"', "'", '(' (command substitution)
    while i < len(s):
        c, top = s[i], stack[-1] if stack else ""
        if top == "'":
            cur += c
            if c == "'": stack.pop()
        elif c == "\\":
            cur += s[i:i + 2]; i += 1
        elif s.startswith("$(", i) and not s.startswith("$((", i):
            cur += "$("; stack.append(("(", cur)); cur = ""; i += 1
        elif isinstance(top, tuple) and c == ")":
            out.append(cur); cur = stack.pop()[1] + "…)"
        elif c == '"':
            cur += c
            stack.pop() if top == '"' else stack.append('"')
        elif c == "'" and top != '"':
            cur += c; stack.append("'")
        elif top != '"' and c in ";|&(){}\n" and not (c in "{}" and (s[i - 1:i] == "$" or "${" in cur.rsplit(" ", 1)[-1])):
            out.append(cur); cur = ""
        else:
            cur += c
        i += 1
    out.append(cur)
    out += [t[1] for t in stack if isinstance(t, tuple)]
    return [re.sub(r"^(?:\s*(?:if|then|else|elif|do|while|until|!|run:|-)\s+)+", "", x.strip()).strip() for x in out if x.strip()]


def logical_lines(text):
    """(start line, joined text, [(line, physical text)]) with backslash continuations joined."""
    buf, start = [], 0
    for n, raw in enumerate(text.split("\n"), 1):
        if not buf: start = n
        cont = re.search(r"(?<!\\)\\\s*$", raw) is not None
        buf.append((n, re.sub(r"\\\s*$", "", raw) if cont else raw))
        if not cont:
            yield start, " ".join(t for _, t in buf), buf
            buf = []
    if buf: yield start, " ".join(t for _, t in buf), buf


def is_comment(line, kind):
    s = line.strip()
    return s.startswith("#") if kind == "sh" else s.startswith(("//", "*", "/*", "#"))


def scan_text(text, kind):
    found, prev = [], ""
    for start, joined, parts in logical_lines(text):
        allowed = ALLOW.search(joined) or (is_comment(prev, kind) and ALLOW.search(prev))
        prev = parts[-1][1]
        if allowed or is_comment(parts[0][1], kind) or not joined.strip():
            continue
        def where(rx):
            return next((n for n, t in parts if rx.search(t)), start)
        hits = {(where(rx), name) for name, rx in (RULES if kind == "sh" else CODE_RULES) if rx.search(joined)}
        if LITERAL.search(joined) and not re.search(r"(?i)example|placeholder|fake|xxxx", joined):
            hits.add((where(LITERAL), "literal-secret"))
        if kind == "sh" and not hits:
            for cmd in split_commands(joined):
                if EXTERNAL.match(cmd) and SECRET_ARG.search(re.sub(r"^(?:\w+=(?:\"[^\"]*\"|'[^']*'|\S*)\s+)+", "", cmd)):
                    hits.add((where(SECRET_ARG), "secret-arg"))
        found += [Finding(*h) for h in sorted(hits)]
    return found


def kind_of(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in SHELL_EXT: return "sh"
    if ext in CODE_EXT: return "code"
    if ".plist" in os.path.basename(path).lower(): return "plist"
    if os.path.basename(path) == "package.json": return "package"
    if ext == "" or os.access(path, os.X_OK):
        try:
            with open(path, "rb") as f: head = f.readline(200)
        except OSError: return None
        if head.startswith(b"#!"):
            if re.search(rb"\b(?:ba|z|da|k)?sh\b", head): return "sh"
            if re.search(rb"python|node|ruby", head): return "code"
    return None


def strings(x):
    if isinstance(x, str): yield x
    elif isinstance(x, dict):
        for v in x.values(): yield from strings(v)
    elif isinstance(x, (list, tuple)):
        for v in x: yield from strings(v)


def scan_file(path):
    kind = kind_of(path)
    if not kind or os.path.getsize(path) > MAX_BYTES: return None
    with open(path, "rb") as f: raw = f.read()
    if kind == "plist":
        try: d = plistlib.loads(raw)
        except Exception: return None
        args = d.get("ProgramArguments", []) if isinstance(d, dict) else []
        texts = [" ".join(a if isinstance(a, str) and " " not in a else "" for a in args), *strings(args)]
        return sorted({Finding(1, f.rule) for t in texts for f in scan_text(t, "sh")})
    text = raw.decode("utf-8", "replace")
    if kind == "package":
        import json
        try: scripts = json.loads(text).get("scripts") or {}
        except Exception: return None
        return sorted({Finding(1, f.rule) for t in strings(scripts) for f in scan_text(t, "sh")})
    return scan_text(text, kind)


def walk(root, exclude):
    if os.path.isfile(root): yield root; return
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and os.path.join(d, x) not in exclude)
        for f in sorted(files):
            p = os.path.join(d, f)
            if p not in exclude and ".bak" not in f and os.path.isfile(p): yield p   # a backup copy is never run


def main(argv):
    exclude, roots, a = {os.path.realpath(__file__)}, [], list(argv)
    exclude.add(os.path.join(os.path.dirname(os.path.realpath(__file__)), "test_check.py"))
    while a:
        x = a.pop(0)
        if x == "--exclude" and a: exclude.add(os.path.realpath(a.pop(0)))
        elif x in ("-h", "--help"): print(__doc__); return 0
        elif x.startswith("-"): print(f"unknown option {x}", file=sys.stderr); return 2
        else: roots.append(x)
    n, bad = 0, 0
    gh = os.environ.get("GITHUB_ACTIONS") == "true"
    for r in roots or ["."]:
        if not os.path.exists(r): print(f"no such path: {r}", file=sys.stderr); return 2
        for p in walk(os.path.realpath(r), exclude):
            try: got = scan_file(p)
            except OSError as e: print(f"could not read {p}: {e.strerror}", file=sys.stderr); return 2
            if got is None: continue
            n += 1
            for f in got:
                bad += 1
                rel = os.path.relpath(p, os.getcwd()); rel = p if rel.startswith("..") else rel
                print(f"{rel}:{f.line}: {f.rule}")
                if gh: print(f"::error file={rel},line={f.line}::secret passed as a command argument ({f.rule})")
    if bad:
        print(f"no-secret-args: {bad} secret(s) passed as a command argument. How to fix: the top of {os.path.relpath(os.path.realpath(__file__))}")
        return 1
    print(f"no-secret-args: clean ({n} files checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
