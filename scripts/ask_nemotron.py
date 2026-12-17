#!/usr/bin/env python3
"""Cliente mínimo para pedir código ao Nemotron via API da NVIDIA.

Uso:
    NVIDIA_API_KEY=... python3 scripts/ask_nemotron.py prompt.txt saida.py
"""
import json
import os
import sys
import urllib.error
import urllib.request

API_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
MODEL = "nvidia/nemotron-3-ultra-550b-a55b"


def main() -> int:
    if len(sys.argv) != 3:
        print("uso: ask_nemotron.py <prompt.txt> <saida.py>", file=sys.stderr)
        return 2

    prompt_path, out_path = sys.argv[1], sys.argv[2]
    key = os.environ.get("NVIDIA_API_KEY")
    if not key:
        print("NVIDIA_API_KEY não definida", file=sys.stderr)
        return 2

    with open(prompt_path, encoding="utf-8") as fh:
        prompt = fh.read()

    payload = {
        "model": MODEL,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Você é um engenheiro de software sênior especialista em Python, "
                    "mineração de criptomoedas e interfaces Tkinter. Responda APENAS com "
                    "código Python válido, sem cercas de markdown, sem explicações."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 8192,
    }

    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        print(f"HTTP {exc.code}: {body[:1200]}", file=sys.stderr)
        return 1

    choice = data["choices"][0]
    content = choice["message"]["content"]
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(content)

    print(
        json.dumps(
            {
                "finish_reason": choice.get("finish_reason"),
                "usage": data.get("usage"),
                "chars": len(content),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
