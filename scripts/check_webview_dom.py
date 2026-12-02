"""Прочитать DOM внутри WebView эмулятора через Chrome DevTools Protocol."""

import asyncio
import json

import httpx
import websockets


async def main() -> None:
    targets = httpx.get("http://127.0.0.1:9222/json", timeout=5).json()
    pages = [t for t in targets if t.get("type") == "page"]
    if not pages:
        raise SystemExit("Нет page-таргетов в WebView")
    page = pages[0]
    print("URL:", page.get("url"))

    async with websockets.connect(page["webSocketDebuggerUrl"]) as ws:
        await ws.send(
            json.dumps(
                {
                    "id": 1,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": "document.body.innerText",
                        "returnByValue": True,
                    },
                }
            )
        )
        while True:
            message = json.loads(await ws.recv())
            if message.get("id") == 1:
                value = message.get("result", {}).get("result", {}).get("value")
                print("--- DOM ---")
                print(value)
                break


if __name__ == "__main__":
    asyncio.run(main())
