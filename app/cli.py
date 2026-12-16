"""CLI: providers/mock, dataset import, batch runs. Gate lands in phase 2."""
import argparse
import asyncio
import json

from pathlib import Path

from sqlalchemy import select

from .config import get_settings
from .db import Base, make_engine, make_session_factory
from .datasets import import_cases, load_builtin, load_builtin_uniserve, parse_cases
from .models import Dataset, Run, Target
from .judging import judge_run
from .runner import create_run, execute_run
from .providers import get_provider_configs
from .targets import MockTarget


def _session():
    engine = make_engine(get_settings().database_url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with factory() as session:
        if session.scalar(select(Target).where(Target.name == "mock-uniserve")) is None:
            session.add(Target(name="mock-uniserve", type="mock", model="mock-uniserve",
                               config_json={"seeded": True}))
            session.commit()
    return factory


def _get_or_create_dataset(session, name: str, version: str, description: str = ""):
    row = session.scalar(select(Dataset).where(
        Dataset.name == name, Dataset.version == version))
    if row is None:
        row = Dataset(name=name, version=version, description=description)
        session.add(row)
        session.commit()
        session.refresh(row)
    return row


def main() -> int:
    parser = argparse.ArgumentParser(prog="unieval")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("providers", help="list OpenAI-compatible providers (keys redacted)")
    mock = sub.add_parser("mock", help="invoke the mock UniServe target once")
    mock.add_argument("question")
    mock.add_argument("--lang", default="zh")
    sub.add_parser("import-uniserve", help="import builtin uniserve-core v1 (246 cases)")
    sub.add_parser("import-vehicle", help="import builtin vehicle-voice-nav v1 (28 cases)")
    imp = sub.add_parser("import", help="import a case file into a dataset version")
    imp.add_argument("file")
    imp.add_argument("--name", required=True)
    imp.add_argument("--version", required=True)
    imp.add_argument("--replace", action="store_true")
    sub.add_parser("datasets", help="list datasets with case counts")
    seed = sub.add_parser("seed-uniserve", help="create/update the UniServe http_api target")
    seed.add_argument("--base-url", default="http://127.0.0.1:9000")
    seed.add_argument("--name", default="uniserve-local")
    seed_lr = sub.add_parser("seed-lightrag", help="create/update the LightRAG http_api target")
    seed_lr.add_argument("--base-url", default="http://127.0.0.1:9621")
    seed_lr.add_argument("--name", default="lightrag-local")
    seed_lr.add_argument("--mode", default="hybrid")
    runp = sub.add_parser("run", help="run a dataset version against a target")
    runp.add_argument("--dataset", default="uniserve-core")
    runp.add_argument("--version", default="v1")
    runp.add_argument("--target", default="uniserve-local")
    runp.add_argument("--concurrency", type=int, default=4)
    runp.add_argument("--timeout", type=float, default=30.0)
    runp.add_argument("--retries", type=int, default=2)
    runp.add_argument("--limit", type=int, default=None)
    runp.add_argument("--suites", default=None, help="comma-separated suite names")
    sub.add_parser("runs", help="list recent runs")
    judgep = sub.add_parser("judge", help="rule-judge an existing run")
    judgep.add_argument("--run", type=int, required=True)
    args = parser.parse_args()

    if args.cmd == "providers":
        print(json.dumps([c.public_dict() for c in get_provider_configs().values()],
                         ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "import-uniserve":
        cases, errors = load_builtin_uniserve()
        with _session()() as session:
            row = _get_or_create_dataset(
                session, "uniserve-core", "v1",
                "UniServe 246-case eval set (core 82 + stage4 164)")
            result = import_cases(session, row, cases)
        result["errors"] = errors
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not errors else 1
    if args.cmd == "import-vehicle":
        version, description, cases, errors = load_builtin("vehicle-voice-nav")
        with _session()() as session:
            row = _get_or_create_dataset(session, "vehicle-voice-nav", version, description)
            result = import_cases(session, row, cases)
        result["errors"] = errors
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not errors else 1
    if args.cmd == "import":
        path = Path(args.file)
        fmt = path.suffix.lower().lstrip(".")
        cases, errors = parse_cases(path.read_text(encoding="utf-8"), fmt)
        with _session()() as session:
            row = _get_or_create_dataset(session, args.name, args.version)
            result = import_cases(session, row, cases, replace=args.replace)
        result["errors"] = errors
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not errors else 1
    if args.cmd == "datasets":
        with _session()() as session:
            rows = session.scalars(select(Dataset).order_by(Dataset.id)).all()
            print(json.dumps([{"id": d.id, "name": d.name, "version": d.version,
                               "case_count": sum((d.suite_counts or {}).values()),
                               "suite_counts": d.suite_counts or {}} for d in rows],
                             ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "seed-uniserve":
        with _session()() as session:
            row = session.scalar(select(Target).where(Target.name == args.name))
            config = {"profile": "uniserve",
                      "auth": {"type": "login",
                               "email_env": "UNISERVE_EVAL_EMAIL",
                               "password_env": "UNISERVE_EVAL_PASSWORD"}}
            if row is None:
                row = Target(name=args.name, type="http_api", base_url=args.base_url,
                             config_json=config)
                session.add(row)
            else:
                row.type, row.base_url, row.config_json = "http_api", args.base_url, config
            session.commit()
            session.refresh(row)
            print(json.dumps({"id": row.id, "name": row.name, "type": row.type,
                              "base_url": row.base_url, "config": row.config_json},
                             ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "seed-lightrag":
        with _session()() as session:
            row = session.scalar(select(Target).where(Target.name == args.name))
            config = {"profile": "lightrag", "mode": args.mode,
                      "api_key_env": "LIGHTRAG_API_KEY"}
            if row is None:
                row = Target(name=args.name, type="http_api",
                             base_url=args.base_url, config_json=config)
                session.add(row)
            else:
                row.type, row.base_url, row.config_json = "http_api", args.base_url, config
            session.commit()
        print(json.dumps({"target": args.name, "base_url": args.base_url,
                          "profile": "lightrag", "mode": args.mode},
                         ensure_ascii=False))
        return 0
    if args.cmd == "run":
        factory = _session()
        with factory() as session:
            dataset = session.scalar(select(Dataset).where(
                Dataset.name == args.dataset, Dataset.version == args.version))
            target = session.scalar(select(Target).where(Target.name == args.target))
            if dataset is None or target is None:
                print("dataset or target not found; import/seed first")
                return 2
            run = create_run(session, dataset=dataset, target=target, config={
                "concurrency": args.concurrency, "timeout_s": args.timeout,
                "retries": args.retries, "limit": args.limit,
                "suites": args.suites.split(",") if args.suites else None})
            run_id = run.id
        result = asyncio.run(execute_run(factory, run_id))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["metrics"]["errors"] == 0 else 1  # fail != CLI error; gate is phase 2
    if args.cmd == "runs":
        with _session()() as session:
            rows = session.scalars(select(Run).order_by(Run.id.desc()).limit(20)).all()
            print(json.dumps([{"id": r.id, "name": r.name, "status": r.status,
                               "metrics": r.metrics_json or {}} for r in rows],
                             ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "judge":
        result = judge_run(_session(), args.run)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "mock":
        out = asyncio.run(MockTarget().invoke({"question": args.question, "lang": args.lang}))
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
