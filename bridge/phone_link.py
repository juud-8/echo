"""Open Echo to your own phone through Tailscale, and show the pairing code.

    python phone_link.py         share the bridge inside your tailnet, print the QR code
    python phone_link.py --off   stop sharing it

"tailscale serve" is private to the devices signed in to your tailnet. This
never uses "tailscale funnel", which would be public. Other serve entries on
this PC are left alone: Echo has its own HTTPS port.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("ECHO_BRIDGE_PORT", "8791"))
HTTPS_PORT = int(os.environ.get("ECHO_PHONE_PORT", "8443"))
TAILSCALE = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"
TARGET = f"http://127.0.0.1:{PORT}"

# version: (data codewords, error-correction codewords), level L, one block each
_SIZES = {3: (55, 15), 4: (80, 20), 5: (108, 26)}


def _ecc(data: list[int], n: int) -> list[int]:
    def mul(a: int, b: int) -> int:
        out = 0
        while b:
            if b & 1:
                out ^= a
            a = (a << 1) ^ (0x11D if a & 0x80 else 0)
            b >>= 1
        return out

    gen, root = [1], 1
    for _ in range(n):
        gen = [a ^ mul(b, root) for a, b in zip(gen + [0], [0] + gen)]
        root = mul(root, 2)
    rem = [0] * n
    for byte in data:
        lead = byte ^ rem[0]
        rem = [r ^ mul(g, lead) for r, g in zip(rem[1:] + [0], gen[1:])]
    return rem


def qr(text: str) -> list[list[bool]]:
    """A QR code (byte mode, level L, mask 0) as rows of dark modules; up to 106 bytes."""
    raw = text.encode()
    version = next((v for v, (cap, _) in _SIZES.items() if len(raw) + 2 <= cap), None)
    if version is None:
        raise ValueError("link too long for the pairing code")
    cap, n_ecc = _SIZES[version]
    bits = f"0100{len(raw):08b}" + "".join(f"{b:08b}" for b in raw) + "0000"
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [(0xEC, 0x11)[i % 2] for i in range(cap - len(data))]
    stream = "".join(f"{b:08b}" for b in data + _ecc(data, n_ecc)) + "0" * 7

    size = 17 + 4 * version
    grid: list[list[bool | None]] = [[None] * size for _ in range(size)]
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                if 0 <= top + r < size and 0 <= left + c < size:
                    ring = max(abs(r - 3), abs(c - 3))
                    grid[top + r][left + c] = ring in (0, 1, 3)
    for r in range(-2, 3):
        for c in range(-2, 3):
            grid[size - 7 + r][size - 7 + c] = max(abs(r), abs(c)) != 1
    for i in range(8, size - 8):
        grid[6][i] = grid[i][6] = i % 2 == 0

    fmt = 0b01000 << 10  # level L, mask 0
    rem = fmt
    for i in range(14, 9, -1):
        if rem >> i & 1:
            rem ^= 0x537 << (i - 10)
    fmt = (fmt | rem) ^ 0x5412
    for i in range(15):  # bit i, least significant first
        dark = bool(fmt >> i & 1)
        grid[i if i < 6 else i + 1 if i < 8 else size - 15 + i][8] = dark
        grid[8][size - 1 - i if i < 8 else 7 if i == 8 else 14 - i] = dark
    grid[size - 8][8] = True

    todo, col, up = iter(stream), size - 1, True
    while col > 0:
        if col == 6:
            col -= 1
        for r in (range(size - 1, -1, -1) if up else range(size)):
            for c in (col, col - 1):
                if grid[r][c] is None:
                    grid[r][c] = (next(todo) == "1") ^ ((r + c) % 2 == 0)
        col, up = col - 2, not up
    return [[bool(x) for x in row] for row in grid]


def draw(grid: list[list[bool]]) -> str:
    """Two rows per line, black on white whatever the terminal's colors are."""
    quiet = 4
    width = len(grid) + 2 * quiet
    rows = [[False] * width for _ in range(quiet)]
    rows += [[False] * quiet + row + [False] * quiet for row in grid]
    rows += [[False] * width for _ in range(quiet + len(rows) % 2)]
    lines = []
    for a, b in zip(rows[::2], rows[1::2]):
        cells = "".join(" ▄▀█"[2 * x + y] for x, y in zip(a, b))
        lines.append(f"\x1b[38;2;0;0;0;48;2;255;255;255m{cells}\x1b[0m")
    return "\n".join(lines)


def _tailscale(*args: str) -> str:
    try:
        p = subprocess.run([str(TAILSCALE), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=30, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        sys.exit("Tailscale is not installed on this PC: https://tailscale.com/download")
    except subprocess.TimeoutExpired as exc:
        shown = exc.stdout or b""
        shown = shown.decode(errors="replace") if isinstance(shown, bytes) else shown
        sys.exit(f"Tailscale did not finish. {shown.strip()}")
    if p.returncode:
        sys.exit(f"Tailscale said: {(p.stderr or p.stdout).strip()}")
    return p.stdout


def current_target(serve: dict, host: str) -> str | None:
    """What this PC already serves on Echo's port: None, or a proxy target / 'something else'."""
    if str(HTTPS_PORT) not in serve.get("TCP", {}):
        return None
    handlers = serve.get("Web", {}).get(f"{host}:{HTTPS_PORT}", {}).get("Handlers", {})
    return handlers["/"].get("Proxy", "something else") if list(handlers) == ["/"] else "something else"


def main(argv: list[str]) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    me = json.loads(_tailscale("status", "--json"))
    host = str(me.get("Self", {}).get("DNSName", "")).rstrip(".")
    if me.get("BackendState") != "Running" or not host:
        sys.exit("Tailscale is not connected on this PC. Open it, sign in, and run this again.")
    target = current_target(json.loads(_tailscale("serve", "status", "--json") or "{}"), host)
    if target not in (None, TARGET):
        sys.exit(f"Port {HTTPS_PORT} already serves {target}. Set ECHO_PHONE_PORT to another port.")
    if "--off" in argv:
        if target:
            _tailscale("serve", f"--https={HTTPS_PORT}", "off")
        print("Echo is no longer shared with your phone.")
        return
    token_file = HERE / "token.txt"
    token = token_file.read_text(encoding="utf-8").strip() if token_file.exists() else ""
    if len(token) < 32:
        sys.exit("Start Echo once first: it makes the pairing key.")
    if target is None:
        _tailscale("serve", "--bg", f"--https={HTTPS_PORT}", TARGET)
    link = f"https://{host}:{HTTPS_PORT}/"
    try:
        print(draw(qr(f"{link}#key={token}")))
    except ValueError:
        pass
    print(f"\nScan this with the iPhone camera (Tailscale must be on), or open {link}\n"
          f"Pairing key: {token}\n\n"
          "Then in Safari: Share > Add to Home Screen.\n"
          "Anyone with this code and access to your tailnet can control this PC. Don't share it.\n"
          "To stop sharing: .\\phone.ps1 --off")
    try:
        urllib.request.urlopen(f"{TARGET}/health", timeout=3).close()
    except OSError:
        print("\nEcho isn't running right now. Start it before you open the link.")


if __name__ == "__main__":
    main(sys.argv[1:])
