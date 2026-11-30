#!/bin/bash
# Run with:  bash Run-Linux.sh      (add sudo for RAM-slot, serial and disk-health details)
cd "$(dirname "$0")" || exit 1
NAME="$(hostname 2>/dev/null || cat /etc/hostname)"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 not found - trying to install it (you may be asked for your password)..."
  if   command -v apt-get >/dev/null; then sudo apt-get install -y python3
  elif command -v dnf     >/dev/null; then sudo dnf install -y python3
  elif command -v yum     >/dev/null; then sudo yum install -y python3
  elif command -v pacman  >/dev/null; then sudo pacman -S --noconfirm python
  elif command -v zypper  >/dev/null; then sudo zypper install -y python3
  fi
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "Please install Python 3 with your package manager and run this again."
  read -r -p "Press Enter to close..."; exit 1
fi

echo "Scanning this PC... (this can take 1-2 minutes)"
python3 pcinfo.py --html "PC-Report-$NAME.html" --json "PC-Report-$NAME.json" --open
echo
echo "Done. Report saved in: $(pwd)/PC-Report-$NAME.html"
if [ -t 0 ]; then read -r -p "Press Enter to close..."; fi
exit 0
