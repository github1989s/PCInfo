#!/bin/bash
# Double-click in Finder to run. (First time: right-click > Open, then click Open.)
cd "$(dirname "$0")" || exit 1
NAME="$(hostname -s 2>/dev/null || hostname)"

PY=""
for c in python3 /usr/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3; do
  if "$c" -c "import sys; assert sys.version_info >= (3, 7)" >/dev/null 2>&1; then PY="$c"; break; fi
done

if [ -z "$PY" ]; then
  echo "Python 3 is needed. macOS will now offer to install the free Apple Command Line Tools."
  echo "Click 'Install', wait for it to finish, then double-click Run-Mac.command again."
  xcode-select --install >/dev/null 2>&1
  read -r -p "Press Enter to close..."
  exit 1
fi

echo "Scanning this Mac... (this can take 1-2 minutes)"
"$PY" pcinfo.py --html "PC-Report-$NAME.html" --json "PC-Report-$NAME.json" --open
echo
echo "Done. Report saved in: $(pwd)/PC-Report-$NAME.html"
read -r -p "Press Enter to close..."
