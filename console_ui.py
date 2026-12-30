"""Keep the one launcher console readable; never clear an unseen result."""
import os,sys

def clear():
    if os.name=="nt":os.system("cls")
    elif sys.stdout.isatty():print("\033[2J\033[H",end="",flush=True)

def pause():
    try:input("\nPress Enter to return to menu...")
    except (EOFError,KeyboardInterrupt):pass
