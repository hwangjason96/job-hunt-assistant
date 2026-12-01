#!/usr/bin/env bash
# Job Hunt Assistant installer (macOS; Linux works where it is free to do so).
# Safe to run as many times as you like. It only prepares the machine:
# choosing and downloading a model happens inside the app.
set -euo pipefail
cd "$(dirname "$0")"

say() { printf '\n==> %s\n' "$*"; }

# 1. Python 3.11 or newer --------------------------------------------------------
say "Step 1 of 6: looking for Python 3.11 or newer"
PY=""
for cand in python3.13 python3.12 python3.11 python3.14 python3; do
  if command -v "$cand" >/dev/null 2>&1 &&
     "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$cand"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.11 or newer was not found."
  echo "Install it, then run this script again:"
  echo "  macOS with Homebrew:  brew install python@3.12"
  echo "  or download it from:  https://www.python.org/downloads/"
  exit 1
fi
echo "Using $PY ($("$PY" --version 2>&1))"

# run.sh uses curl to see whether Ollama and the app are up.
if ! command -v curl >/dev/null 2>&1; then
  echo "curl was not found, and the launcher needs it."
  echo "Install it, then run this script again:"
  echo "  macOS with Homebrew:  brew install curl"
  echo "  Debian/Ubuntu:        sudo apt install curl"
  exit 1
fi

# 2. Ollama (optional) -----------------------------------------------------------
say "Step 2 of 6: checking for Ollama"
if command -v ollama >/dev/null 2>&1 || [ -d "/Applications/Ollama.app" ]; then
  echo "Ollama is already installed."
else
  echo "Ollama is a free program that runs AI models on your own computer, so your"
  echo "resume never leaves this machine. It is optional: without it, the app offers"
  echo "hosted AI services only (those cost money and receive your resume text)."
  answer="n"
  if [ -t 0 ]; then
    read -r -p "Install Ollama now? [y/N] " answer || answer="n"
  else
    echo "Not running in a terminal, so skipping the question (answer: no)."
  fi
  case "$answer" in
    y|Y|yes|YES)
      if command -v brew >/dev/null 2>&1; then
        echo "Installing Ollama with Homebrew..."
        brew install ollama
      else
        echo "Homebrew was not found. Download Ollama from https://ollama.com/download,"
        echo "install it, then run this script again."
      fi ;;
    *) echo "Skipping Ollama. You can run this script again later to add it." ;;
  esac
fi

# 3. Python environment ----------------------------------------------------------
say "Step 3 of 6: creating the Python environment in .venv and installing packages"
if [ ! -x .venv/bin/python ]; then
  if ! "$PY" -m venv .venv; then
    rm -rf .venv
    echo "Python could not create its environment. On Debian/Ubuntu the piece that"
    echo "does this is a separate package. Install it, then run this script again:"
    echo "  sudo apt install python3-venv"
    exit 1
  fi
  echo "Created .venv"
else
  echo ".venv already exists; reusing it."
fi
.venv/bin/python -m pip install --quiet --upgrade pip
echo "Installing packages (the first time, this downloads a few hundred MB)..."
.venv/bin/python -m pip install --quiet -r requirements.txt
echo "Packages are installed."

# 3b. Pango, the text library the PDF writer draws resumes with -------------------
echo "Checking that resume PDFs can be written..."
if .venv/bin/python -c "from app import render; render._weasyprint()" >/dev/null 2>&1; then
  echo "The PDF writer works."
else
  echo "Writing resume PDFs needs Pango, a free text-drawing library, which is missing."
  answer="n"
  if command -v brew >/dev/null 2>&1; then
    if [ -t 0 ]; then
      read -r -p "Install Pango with Homebrew now? [y/N] " answer || answer="n"
    else
      echo "Not running in a terminal, so skipping the question (answer: no)."
    fi
    case "$answer" in
      y|Y|yes|YES) echo "Installing Pango with Homebrew..."; brew install pango ;;
      *) echo "Skipping. Everything else works; Apply will explain how to add it later." ;;
    esac
  else
    echo "Install it, then run this script again:"
    echo "  macOS:          install Homebrew from https://brew.sh, then: brew install pango"
    echo "  Debian/Ubuntu:  sudo apt install libpango-1.0-0 libpangoft2-1.0-0"
  fi
fi

# 3c. LaTeX, which typesets the resumes ------------------------------------------------
echo "Checking for LaTeX, which typesets your resumes..."
if command -v pdflatex >/dev/null 2>&1 || [ -x /Library/TeX/texbin/pdflatex ]; then
  echo "LaTeX is installed."
  # The resume template needs these four pieces. BasicTeX and full TeX Live have
  # them all; a trimmed Linux install may not.
  KPSE="$(command -v kpsewhich 2>/dev/null || true)"
  [ -z "$KPSE" ] && [ -x /Library/TeX/texbin/kpsewhich ] && KPSE=/Library/TeX/texbin/kpsewhich
  if [ -n "$KPSE" ]; then
    missing=""
    for sty in geometry iftex lmodern hyperref; do
      "$KPSE" "$sty.sty" >/dev/null 2>&1 || missing="$missing $sty"
    done
    if [ -n "$missing" ]; then
      echo "But these LaTeX packages are missing:$missing"
      echo "Until they are added, resumes are written in the plainer look. To add them:"
      echo "  macOS:          sudo tlmgr install$(echo "$missing" | sed 's/lmodern/lm/')"
      echo "  Debian/Ubuntu:  sudo apt install texlive-latex-base texlive-latex-recommended lmodern"
    else
      echo "The LaTeX packages the resume template needs are all there."
    fi
  fi
else
  echo "LaTeX is not installed. With it, resumes are typeset in the classic LaTeX resume"
  echo "style. Without it the app still writes PDFs, in a plainer look."
  answer="n"
  if command -v brew >/dev/null 2>&1; then
    if [ -t 0 ]; then
      read -r -p "Install BasicTeX (about 100 MB) with Homebrew now? [y/N] " answer || answer="n"
    else
      echo "Not running in a terminal, so skipping the question (answer: no)."
    fi
    case "$answer" in
      y|Y|yes|YES) echo "Installing BasicTeX with Homebrew..."; brew install --cask basictex ;;
      *) echo "Skipping. To add it later: brew install --cask basictex" ;;
    esac
  else
    echo "To add it later:"
    echo "  macOS:          install Homebrew from https://brew.sh, then: brew install --cask basictex"
    echo "  Debian/Ubuntu:  sudo apt install texlive-latex-base texlive-fonts-recommended lmodern"
  fi
fi

# 4. .env ------------------------------------------------------------------------
say "Step 4 of 6: checking the .env settings file"
if [ -f .env ]; then
  echo ".env already exists; leaving it untouched."
else
  cp .env.example .env
  chmod 600 .env
  echo "Created .env from .env.example. The app will ask for any keys it needs."
fi

# 5 and 6. Start Ollama, launch the app -----------------------------------------
say "Steps 5 and 6: handing over to run.sh to start everything"
exec ./run.sh
