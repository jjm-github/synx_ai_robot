#!/usr/bin/env python3
"""Настройка бот-воркеров по инстансам (data-bots/<instance>/).

Каждый воркер — отдельный процесс со своим каталогом данных и своим
`config.json`. Поэтому LLM-провайдер, ключ, модель и список проектов
задаются независимо.

    python tools/bot_instances.py list
    python tools/bot_instances.py show synks.ru
    python tools/bot_instances.py set-ai bbm.synks.ru \
        --base-url https://api.openai.com/v1 --model gpt-4.1-mini \
        --api-key sk-...
    python tools/bot_instances.py set-projects bbm.synks.ru \
        --projects colossus,liberia,newone,synx_prodvizhenie
    python tools/bot_instances.py set-synx dev ...  # base_url/login/password
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data-bots"


def instances() -> list[Path]:
    if not DATA.is_dir():
        return []
    return sorted(p for p in DATA.iterdir() if (p / "config.json").is_file())


def load(path: Path) -> dict:
    return json.loads((path / "config.json").read_text(encoding="utf-8"))


def save(path: Path, cfg: dict) -> None:
    (path / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def mask(value: str) -> str:
    text = str(value or "")
    if not text:
        return "—"
    if len(text) <= 8:
        return "*" * len(text)
    return text[:4] + "…" + text[-4:]


def resolve(name: str) -> Path:
    path = DATA / name
    if not (path / "config.json").is_file():
        raise SystemExit(f"нет инстанса {name}: {path}/config.json")
    return path


def cmd_list(_args) -> int:
    rows = []
    for path in instances():
        cfg = load(path)
        ai = cfg.get("ai") or {}
        worker = {}
        wpath = path / "bot_worker.json"
        if wpath.is_file():
            worker = json.loads(wpath.read_text(encoding="utf-8"))
        rows.append((
            path.name,
            (cfg.get("synx") or {}).get("base_url", ""),
            ai.get("model", ""),
            ai.get("base_url", ""),
            "да" if ai.get("api_key") else "нет",
            str((worker.get("worker") or {}).get("listen_port", "")),
            ",".join((cfg.get("synx") or {}).get("projects") or []),
        ))
    headers = ("инстанс", "synx", "модель", "провайдер", "ключ", "порт", "проекты")
    widths = [max(len(str(r[i])) for r in rows + [headers]) for i in range(len(headers))]
    line = "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    print(line)
    print("  ".join("-" * widths[i] for i in range(len(headers))))
    for r in rows:
        print("  ".join(str(r[i]).ljust(widths[i]) for i in range(len(headers))))
    return 0


def cmd_show(args) -> int:
    cfg = load(resolve(args.instance))
    ai = cfg.get("ai") or {}
    synx = cfg.get("synx") or {}
    print(f"инстанс: {args.instance}")
    print(f"synx:    {synx.get('base_url')}  login={synx.get('login')}")
    print(f"проекты: {', '.join(synx.get('projects') or []) or '—'}")
    print(f"LLM:     {ai.get('base_url')}  model={ai.get('model')}  "
          f"key={mask(ai.get('api_key'))}")
    print(f"         temperature={ai.get('temperature')} "
          f"max_tokens={ai.get('max_tokens')} timeout={ai.get('timeout')}")
    return 0


def cmd_set_ai(args) -> int:
    path = resolve(args.instance)
    cfg = load(path)
    ai = cfg.setdefault("ai", {})
    if args.base_url is not None:
        ai["base_url"] = args.base_url
    if args.model is not None:
        ai["model"] = args.model
    if args.api_key is not None:
        ai["api_key"] = args.api_key
    if args.temperature is not None:
        ai["temperature"] = args.temperature
    if args.max_tokens is not None:
        ai["max_tokens"] = args.max_tokens
    if args.timeout is not None:
        ai["timeout"] = args.timeout
    save(path, cfg)
    print(f"{args.instance}: провайдер обновлён")
    return cmd_show(argparse.Namespace(instance=args.instance))


def cmd_set_projects(args) -> int:
    path = resolve(args.instance)
    cfg = load(path)
    projects = [p.strip() for p in str(args.projects or "").split(",") if p.strip()]
    cfg.setdefault("synx", {})["projects"] = projects
    save(path, cfg)
    print(f"{args.instance}: проекты = {', '.join(projects) or '—'}")
    return 0


def cmd_set_synx(args) -> int:
    path = resolve(args.instance)
    cfg = load(path)
    synx = cfg.setdefault("synx", {})
    if args.base_url is not None:
        synx["base_url"] = args.base_url
    if args.login is not None:
        synx["login"] = args.login
    if args.password is not None:
        synx["password"] = args.password
    if args.token is not None:
        synx["token"] = args.token
    save(path, cfg)
    print(f"{args.instance}: synx обновлён")
    return cmd_show(argparse.Namespace(instance=args.instance))


def main() -> int:
    ap = argparse.ArgumentParser(description="настройка бот-воркеров по инстансам")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="таблица инстансов").set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="показать настройки инстанса")
    p.add_argument("instance")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("set-ai", help="провайдер/модель/ключ для воркера")
    p.add_argument("instance")
    p.add_argument("--base-url")
    p.add_argument("--model")
    p.add_argument("--api-key")
    p.add_argument("--temperature", type=float)
    p.add_argument("--max-tokens", type=int)
    p.add_argument("--timeout", type=int)
    p.set_defaults(func=cmd_set_ai)

    p = sub.add_parser("set-projects", help="список проектов инстанса")
    p.add_argument("instance")
    p.add_argument("--projects", required=True, help="через запятую")
    p.set_defaults(func=cmd_set_projects)

    p = sub.add_parser("set-synx", help="адрес/логин/пароль synx")
    p.add_argument("instance")
    p.add_argument("--base-url")
    p.add_argument("--login")
    p.add_argument("--password")
    p.add_argument("--token")
    p.set_defaults(func=cmd_set_synx)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
