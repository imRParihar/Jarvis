from __future__ import annotations

import asyncio
import time

from ..hands import HandsError

PAGE_APPS = ["com.google.Chrome", "com.google.Chrome.canary", "com.brave.Browser", "com.microsoft.edgemac", "company.thebrowser.Browser",
             "com.vivaldi.Vivaldi", "org.chromium.Chromium", "com.apple.Safari"]
BUSY = ("busyindicator", "progressindicator")
LOADING = "\n(the window was still changing — it may still be loading; look again in a moment)"


async def look(h, where: dict | None = None, numbered: bool = False, max_lines: int = 300, pages: bool = True) -> dict | None:
    args = {"max_lines": max_lines, "register": numbered, **(where or {})}
    if not pages and "root" not in args:
        args["skip_bundles"] = PAGE_APPS
    try:
        r = await h.call("ax.view", _timeout=20, **args)
    except HandsError:
        return None
    return None if r.get("skipped") else r


def keys(view: dict | None) -> set[str]:
    return {str(i.get("key")) for i in (view or {}).get("items", [])}


def busy(view: dict | None) -> bool:
    return any(k.startswith(BUSY) and "(disabled)" not in k for k in keys(view))


async def settle(h, where: dict | None = None, first: dict | None = None, limit: float = 2.5, pages: bool = True) -> tuple[dict | None, bool]:
    prev = first or await look(h, where, pages=pages)
    if prev is None:
        return None, True
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        await asyncio.sleep(0.4)
        cur = await look(h, where, pages=pages)
        if cur is None:
            return prev, True
        if keys(cur) == keys(prev) and not busy(cur):
            return cur, True
        prev = cur
    return prev, False


async def before(h, where: dict | None = None, pages: bool = True) -> set[str] | None:
    v = await look(h, where, pages=pages)
    return keys(v) if v is not None else None


async def changes(h, where: dict | None, seen: set[str] | None, pages: bool = True, show: int = 25) -> str:
    if seen is None:
        return ""
    _, steady = await settle(h, where, pages=pages)
    r = await look(h, where, numbered=True, pages=pages)
    if r is None:
        return ""
    items = r.get("items", [])
    new = [f"[{i['id']}] {i['key']}" for i in items if str(i.get("key")) not in seen]
    gone = len(seen - {str(i.get("key")) for i in items})
    note = "" if steady else LOADING
    if not new and not gone:
        return "\nThe window's controls look the same as before." + note
    head = (r.get("outline") or "").splitlines()[0] if r.get("outline") else "the window"
    text = f"\nNow in {head}" + (" — new or changed:\n" + "\n".join(new[:show]) if new else ":")
    if len(new) > show:
        text += f"\n… and {len(new) - show} more (ui view to see everything)"
    if gone:
        text += f"\n({gone} element{'s' if gone != 1 else ''} gone)"
    return text + note


async def opened(h, where: dict, limit: float, lines: int = 45) -> dict | None:
    first = await look(h, where, pages=False)
    if first is None:
        return None
    await settle(h, where, first=first, limit=limit, pages=False)
    return await look(h, where, numbered=True, max_lines=lines, pages=False)


async def read(h, args: dict, limit: float = 2.5) -> tuple[dict, bool]:
    r = await h.call("ax.read", _timeout=25, **args)
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        await asyncio.sleep(0.5)
        again = await h.call("ax.read", _timeout=25, **args)
        if again.get("text") == r.get("text"):
            return again, True
        r = again
    return r, False
