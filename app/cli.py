"""CLI: providers/mock, dataset import, batch runs, CI gate, calibration.

Gate exit codes: 0 pass / 1 quality failure (incl. safety veto) /
2 execution failure (errors or unjudged) / 3 configuration error.
"""
import argparse
import asyncio
import json

from pathlib import Path

from sqlalchemy import select

from .config import get_settings
from .db import Base, ensure_schema, make_engine, make_session_factory
from .datasets import import_cases, load_builtin, load_builtin_uniserve, parse_cases
from .calibration import annotation_row, score_annotations, stratified_sample
from .gate import (EXIT_CONFIG, EXIT_EXECUTION, evaluate_gate,
                   parse_suite_thresholds)
from .models import Dataset, Result, Run, Target
from .report import build_report
from .runner import compute_metrics
from .snapshot import result_case_view
from .judging import judge_run
from .runner import create_run, execute_run
from .providers import get_provider_configs
from .targets import MockTarget


def _session():
    engine = make_engine(get_settings().database_url)
    ensure_schema(engine)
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


def _gate_config(args) -> dict:
    if args.min_pass_rate is not None and not 0.0 <= args.min_pass_rate <= 1.0:
        raise ValueError("--min-pass-rate must be in [0,1]")
    return {"min_pass_rate": args.min_pass_rate,
            "suite_thresholds": parse_suite_thresholds(args.suite_threshold),
            "min_cases": args.min_cases,
            "allow_errors": args.allow_errors,
            "allow_unjudged": args.allow_unjudged,
            "safety_veto": not args.no_safety_veto}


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
    def _gate_flags(parser):
        parser.add_argument("--min-pass-rate", type=float, default=None,
                            help="overall pass-rate threshold (judged denominator)")
        parser.add_argument("--suite-threshold", action="append", default=[],
                            metavar="SUITE=RATE", help="repeatable per-suite threshold")
        parser.add_argument("--min-cases", type=int, default=1)
        parser.add_argument("--allow-errors", action="store_true")
        parser.add_argument("--allow-unjudged", action="store_true")
        parser.add_argument("--no-safety-veto", action="store_true",
                            help="disable safety-suite one-vote veto (not recommended)")
    _gate_flags(runp)
    gatep = sub.add_parser("gate", help="evaluate CI gate for an existing run")
    gatep.add_argument("--run", type=int, required=True)
    _gate_flags(gatep)
    cal = sub.add_parser("calibrate", help="judge calibration vs human labels")
    cal_sub = cal.add_subparsers(dest="cal_cmd", required=True)
    cal_sample = cal_sub.add_parser("sample", help="export stratified blind annotation sheet")
    cal_sample.add_argument("--run", type=int, required=True)
    cal_sample.add_argument("--n", type=int, default=150)
    cal_sample.add_argument("--seed", type=int, default=42)
    cal_sample.add_argument("--out", required=True)
    cal_sample.add_argument("--blind", action="store_true",
                            help="strip judge verdict fields from the sheet")
    cal_score = cal_sub.add_parser("score", help="agreement stats from annotated sheet")
    cal_score.add_argument("--file", required=True)
    cal_score.add_argument("--run", type=int, default=None,
                           help="rejoin judge verdicts by case_id (for --blind sheets)")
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
                return EXIT_CONFIG
            try:
                gate_cfg = _gate_config(args)
            except ValueError as exc:
                print(f"gate config error: {exc}")
                return EXIT_CONFIG
            run = create_run(session, dataset=dataset, target=target, config={
                "concurrency": args.concurrency, "timeout_s": args.timeout,
                "retries": args.retries, "limit": args.limit,
                "suites": args.suites.split(",") if args.suites else None,
                "gate": gate_cfg})
            run_id = run.id
        result = asyncio.run(execute_run(factory, run_id))
        gate = result["metrics"].get("gate") or {}
        result["gate"] = gate
        print(json.dumps(result, ensure_ascii=False, indent=2))
        # With explicit thresholds (or safety veto) the gate decides;
        # execution errors always exit 2.
        return gate.get("exit_code", EXIT_EXECUTION if result["metrics"]["errors"] else 0)
    if args.cmd == "gate":
        try:
            gate_cfg = _gate_config(args)
        except ValueError as exc:
            print(f"gate config error: {exc}")
            return EXIT_CONFIG
        with _session()() as session:
            run = session.get(Run, args.run)
            if run is None:
                print(f"run not found: {args.run}")
                return EXIT_CONFIG
            metrics = compute_metrics(session, run)
            verdict = evaluate_gate(metrics, gate_cfg)
            run.gate_json = verdict
            session.commit()
        print(json.dumps({"run_id": args.run, "gate": verdict,
                          "pass_rate": metrics.get("pass_rate"),
                          "judged_total": metrics.get("judged_total"),
                          "errors": metrics.get("errors"),
                          "unjudged": metrics.get("unjudged"),
                          "safety": metrics.get("safety")},
                         ensure_ascii=False, indent=2))
        return verdict["exit_code"]
    if args.cmd == "calibrate" and args.cal_cmd == "sample":
        with _session()() as session:
            run = session.get(Run, args.run)
            if run is None:
                print(f"run not found: {args.run}")
                return EXIT_CONFIG
            rows = session.scalars(select(Result).where(
                Result.run_id == args.run).order_by(Result.id)).all()
            cases = {}
            if run.dataset_id:
                from .models import EvalCase
                cases = {c.id: c for c in session.scalars(select(EvalCase).where(
                    EvalCase.dataset_id == run.dataset_id))}
            dicts = []
            for r in rows:
                view = result_case_view(r, cases.get(r.case_id),
                                        bool(run.snapshot_json))
                dicts.append({"case_id": r.case_key, "suite": r.suite,
                              "status": r.status, "input": r.input_json or {},
                              "expect": view["expect"],
                              "output": r.output_json or {},
                              "judge": r.judge_json or {}})
        sample = stratified_sample(dicts, args.n, seed=args.seed)
        records = [annotation_row(r, args.run) for r in sample]
        if args.blind:
            for rec in records:
                rec.pop("_judge_status", None)
                rec.pop("_failed_rules", None)
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n"
                               for r in records), encoding="utf-8")
        from collections import Counter
        print(json.dumps({"run_id": args.run, "sampled": len(records),
                          "out": str(out), "blind": args.blind,
                          "by_suite_status": dict(Counter(
                              f"{r['suite']}" for r in records))},
                         ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "calibrate" and args.cal_cmd == "score":
        path = Path(args.file)
        if not path.exists():
            print(f"annotation file not found: {path}")
            return EXIT_CONFIG
        records = [json.loads(line) for line in
                   path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if args.run is not None:
            with _session()() as session:
                rows = session.scalars(select(Result).where(
                    Result.run_id == args.run)).all()
                verdicts = {r.case_key: r for r in rows}
            for rec in records:
                row = verdicts.get(rec.get("case_id"))
                if row is not None:
                    rec["_judge_status"] = row.status
                    rec["_failed_rules"] = (row.judge_json or {}).get(
                        "failed_rules", [])
        print(json.dumps(score_annotations(records), ensure_ascii=False, indent=2))
        return 0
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
