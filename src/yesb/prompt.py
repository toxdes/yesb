"""ASCII terminal prompts. Plain line prompts when stdin or stdout is not a terminal."""

import os
import sys

UP, DOWN, SPACE, ENTER, INTERRUPT = "up", "down", "space", "enter", "interrupt"
KEYS = {"\x1b[A": UP, "\x1bOA": UP, "k": UP, "\x1b[B": DOWN, "\x1bOB": DOWN, "j": DOWN,
        " ": SPACE, "\r": ENTER, "\n": ENTER, "\x03": INTERRUPT}


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty()


def text(question, default="", check=None):
    """Ask for a line; Enter keeps default. check returns a problem or None."""
    while True:
        answer = _ask(question, default).strip() or default
        problem = check(answer) if check else None
        if problem is None:
            return answer
        print(f"  ! {problem}")


def confirm(question, default=True):
    hint = "Y/n" if default else "y/N"
    while True:
        answer = input(f"? {question} ({hint}): ").strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes", "n", "no"):
            return answer.startswith("y")
        print("  ! answer y or n")


def checkboxes(question, options, selected, check=None):
    """Pick any of options, (key, label) pairs; returns the chosen keys in option order."""
    while True:
        if interactive():
            chosen = _menu(question, options, set(selected), multiple=True)
        else:
            chosen = _typed(question, options, selected)
        problem = check(chosen) if check else None
        if problem is None:
            return chosen
        print(f"  ! {problem}")


def choice(question, options, default):
    """Pick one of options, (key, label) pairs."""
    if interactive():
        return _menu(question, options, {default}, multiple=False)[0]
    keys = [key for key, _ in options]
    while True:
        answer = input(f"? {question} ({' '.join(keys)}) [{default}]: ").strip() or default
        if answer in keys:
            return answer
        print(f"  ! one of: {' '.join(keys)}")


def _ask(question, default):
    """input() with default already typed in on a terminal with readline, else shown in brackets."""
    plain = f"? {question} [{default}]: " if default else f"? {question}: "
    if not interactive():
        return input(plain)
    try:
        import readline
    except ImportError:
        return input(plain)
    readline.set_startup_hook(lambda: readline.insert_text(default))
    try:
        return input(f"? {question}: ")
    finally:
        readline.set_startup_hook()


def _typed(question, options, selected):
    keys = [key for key, _ in options]
    while True:
        line = input(f"? {question} ({' '.join(keys)}) [{' '.join(selected)}]: ")
        chosen = line.replace(",", " ").split() if line.strip() else list(selected)
        unknown = [key for key in chosen if key not in keys]
        if not unknown:
            return [key for key in keys if key in chosen]
        print(f"  ! unknown: {' '.join(unknown)}")


def render(options, chosen, cursor, multiple):
    """The menu lines: > marks the cursor, [x] a chosen option."""
    lines = []
    for index, (key, label) in enumerate(options):
        pointer = ">" if index == cursor else " "
        mark = ("[x] " if key in chosen else "[ ] ") if multiple else ""
        lines.append(f"  {pointer} {mark}{label}")
    return lines


def step(options, chosen, cursor, key, multiple):
    """Apply one key; returns (chosen, cursor, done)."""
    if key == INTERRUPT:
        raise KeyboardInterrupt
    if key == UP:
        cursor = (cursor - 1) % len(options)
    elif key == DOWN:
        cursor = (cursor + 1) % len(options)
    elif key == SPACE and multiple:
        chosen = chosen ^ {options[cursor][0]}
    elif key == ENTER:
        if not multiple:
            chosen = {options[cursor][0]}
        return chosen, cursor, True
    return chosen, cursor, False


def _menu(question, options, chosen, multiple):
    import termios
    import tty

    hint = "space toggles, enter confirms" if multiple else "enter selects"
    print(f"? {question} ({hint}):")
    cursor = next((index for index, (key, _) in enumerate(options) if key in chosen), 0)
    descriptor = sys.stdin.fileno()
    saved = termios.tcgetattr(descriptor)
    done = False
    try:
        tty.setraw(descriptor)
        while not done:
            sys.stdout.write("\r\n".join(render(options, chosen, cursor, multiple)) + "\r\n")
            sys.stdout.flush()
            key = KEYS.get(_read_key(descriptor))
            if key:
                chosen, cursor, done = step(options, chosen, cursor, key, multiple)
            sys.stdout.write(f"\x1b[{len(options)}A\x1b[J")
    finally:
        termios.tcsetattr(descriptor, termios.TCSADRAIN, saved)
    keys = [key for key, _ in options if key in chosen]
    labels = [label for key, label in options if key in chosen]
    sys.stdout.write(f"\x1b[1A\x1b[2K? {question}: {', '.join(labels) or '(none)'}\n")
    return keys


def _read_key(descriptor):
    key = os.read(descriptor, 1).decode(errors="replace")
    if key == "\x1b":
        key += os.read(descriptor, 2).decode(errors="replace")
    return key
