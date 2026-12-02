"""No real key, password or private file is ever saved into the code. Every file git tracks (or is about to) is
read and checked for the shapes real secrets have. The made-up keys the tests use are marked as such and allowed."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATTERNS = {
    "Stripe key": r"\b(?:sk|rk)_live_[A-Za-z0-9]{16,}",
    "Stripe webhook secret": r"\bwhsec_[A-Za-z0-9]{24,}",
    "OpenAI or Anthropic key": r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}",
    "Groq key": r"\bgsk_[A-Za-z0-9]{40,}",
    "Google key": r"\bAIza[0-9A-Za-z_-]{35}",
    "GitHub token": r"\b(?:ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,})",
    "AWS key": r"\bAKIA[0-9A-Z]{16}\b",
    "private key": r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
    "Telegram bot token": r"\b\d{8,10}:AA[A-Za-z0-9_-]{33}\b",
    "database password": r"\b(?:postgres|postgresql|mysql|mongodb(?:\+srv)?)://[^:\s/]+:(?!\$\{)[^@\s]{6,}@",
}
FAKE = re.compile(r"PLANTED|server-key|test-key|example|placeholder|your[_-]|xxxx|0123456789abcdef", re.I)
NEVER = re.compile(r"(^|/)(\.env(\..+)?|.*\.pem|.*\.key|id_rsa.*|.*client_secret.*\.json|cookies\.txt)$")

files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                       capture_output=True, text=True, check=True).stdout.splitlines()
found = []
for name in files:
    if NEVER.search(name) and not name.endswith(".env.example"):
        found.append(f"{name}: a file of this kind must never be saved in the code")
        continue
    p = ROOT / name
    if not p.is_file() or p.stat().st_size > 2_000_000 or p.suffix in (".ttf", ".otf", ".png", ".jpg", ".mp4", ".webp", ".ico"):
        continue
    text = p.read_text(encoding="utf-8", errors="ignore")
    for what, rx in PATTERNS.items():
        for m in re.finditer(rx, text):
            line = text[text.rfind("\n", 0, m.start()) + 1: text.find("\n", m.end())]
            if not FAKE.search(line):
                found.append(f"{name}: looks like a real {what} ({m.group(0)[:10]}…)")

for f in found:
    print("FAIL " + f)
print(f"{len(files)} files checked: " + ("no secrets" if not found else f"{len(found)} problem(s)"))
print("ALL PASSED" if not found else f"{len(found)} failed")
sys.exit(1 if found else 0)
