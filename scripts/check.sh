#!/usr/bin/env bash
# Health check for Offcuts and the Posting Desk: run it before pushing, and GitHub runs it on every push.
#   bash scripts/check.sh
# Needs python3 (with pyflakes: pip install pyflakes) and node 20+. Nothing here touches the live Desk.
set -u
cd "$(dirname "$0")/.."
fail=0
step() { echo; echo "== $1"; }

step "Python: compiles"
python3 -m py_compile *.py || fail=1
find . -name __pycache__ -prune -exec rm -rf {} +

step "Python: pyflakes (unused names, undefined names, typos)"
python3 -m pyflakes *.py || fail=1

step "Posting Desk page script"
node --check desk/public/app.js || fail=1

step "Scripts inside the HTML pages"
tmp=$(mktemp -d)
python3 - "$tmp" assets/*.html desk/public/index.html <<'PY' || fail=1
import re, subprocess, sys
out, bad = sys.argv[1], 0
for page in sys.argv[2:]:
    src = open(page, encoding="utf-8").read()
    for i, js in enumerate(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", src, re.S)):
        f = f"{out}/{i}.mjs" if "import " in js else f"{out}/{i}.js"
        open(f, "w").write(js)
        r = subprocess.run(["node", "--check", f], capture_output=True, text=True)
        if r.returncode:
            bad = 1
            print(f"{page} (script {i + 1}):\n{r.stderr}")
sys.exit(bad)
PY
rm -rf "$tmp"

step "Posting Desk server (TypeScript, strict)"
if [ -d desk/node_modules ]; then
  (cd desk && npx -y -p typescript@5 tsc --noEmit --strict --target es2022 --module nodenext \
     --moduleResolution nodenext --skipLibCheck netlify/functions/api.mts) || fail=1
else
  echo "skipped: run 'npm install' in desk/ first"
fi

echo
[ $fail = 0 ] && echo "All checks passed." || echo "Some checks failed (see above)."
exit $fail
