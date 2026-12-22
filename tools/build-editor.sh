#!/bin/bash
# Optional build step for maintainers. Both VMs use the committed static assets.
set -euo pipefail
cd "$(dirname "$0")/.."
dest=$PWD/app/static
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
npm install --no-audit --no-fund --ignore-scripts codemirror@5.65.21 esbuild@0.28.2
cat > editor.js <<'JS'
import CodeMirror from "codemirror"
import "codemirror/lib/codemirror.css"
import "codemirror/mode/python/python"
import "codemirror/mode/clike/clike"
import "codemirror/addon/edit/closebrackets"
import "codemirror/addon/edit/matchbrackets"
import "codemirror/addon/comment/comment"
import "codemirror/addon/hint/show-hint"
import "codemirror/addon/hint/show-hint.css"
import "codemirror/addon/selection/active-line"
window.CodeMirror = CodeMirror
JS
node_modules/.bin/esbuild editor.js --bundle --minify --outfile=codemirror.js
for file in codemirror.js codemirror.css; do
    { echo '/*! CodeMirror 5.65.21'; cat node_modules/codemirror/LICENSE; echo '*/'; cat "$file"; } > "$dest/$file"
done
