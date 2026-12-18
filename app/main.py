import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from sqlalchemy import inspect, select, text

from . import __version__
from .config import get_settings
from .db import Base, ensure_schema, make_engine, make_session_factory
from .datasets import (case_to_dict, export_cases, import_cases, load_builtin,
                       load_builtin_uniserve, parse_cases)
from .models import Dataset, EvalCase, Result, Run, Target
from .providers import get_provider_configs
from .judging import judge_run
from .report import build_report, report_markdown
from .runner import create_run, execute_run
from .snapshot import result_case_view
from .schemas import DatasetCreate, ImportRequest, InvokeRequest, RunCreate, TargetCreate
from .targets import MockTarget, TargetError, build_target

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
EXPECTED_TABLES = ["datasets", "cases", "targets", "runs", "results"]


def _target_dict(t: Target) -> dict:
    return {"id": t.id, "name": t.name, "type": t.type, "base_url": t.base_url,
            "model": t.model, "prompt_version": t.prompt_version,
            "config": t.config_json or {}, "enabled": t.enabled}


def _dataset_dict(d: Dataset) -> dict:
    counts = d.suite_counts or {}
    return {"id": d.id, "name": d.name, "version": d.version,
            "description": d.description, "suite_counts": counts,
            "case_count": sum(counts.values())}


def create_app(database_url: str | None = None) -> FastAPI:
    settings = get_settings()
    engine = make_engine(database_url or settings.database_url)
    session_factory = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ensure_schema(engine)
        with session_factory() as session:
            exists = session.scalar(select(Target).where(Target.name == "mock-uniserve"))
            if exists is None:
                session.add(Target(name="mock-uniserve", type="mock",
                                   model="mock-uniserve", config_json={"seeded": True}))
                session.commit()
        yield

    app = FastAPI(title="UniEval", version=__version__, lifespan=lifespan)
    read_only = settings.read_only

    @app.middleware("http")
    async def read_only_guard(request: Request, call_next):
        if read_only and request.method not in ("GET", "HEAD", "OPTIONS"):
            return JSONResponse(
                {"detail": "read-only demo: write operations are disabled"},
                status_code=403)
        return await call_next(request)
    app.state.engine = engine
    app.state.session_factory = session_factory

    @app.get("/")
    def index():
        page = WEB_DIR / "index.html"
        if page.exists():
            return FileResponse(page)
        return JSONResponse({"service": "UniEval", "version": __version__, "docs": "/docs"})

    _ASSET_TYPES = {".png": "image/png", ".svg": "image/svg+xml",
                    ".ico": "image/x-icon", ".jpg": "image/jpeg"}

    @app.get("/assets/{name}")
    def asset(name: str):
        suffix = Path(name).suffix.lower()
        if "/" in name or "\\" in name or suffix not in _ASSET_TYPES:
            raise HTTPException(404, "not found")
        path = WEB_DIR / "assets" / name
        if not path.exists():
            raise HTTPException(404, "not found")
        return FileResponse(path, media_type=_ASSET_TYPES[suffix])

    @app.get("/favicon.ico")
    def favicon():
        path = WEB_DIR / "assets" / "favicon.ico"
        if not path.exists():
            raise HTTPException(404, "not found")
        return FileResponse(path, media_type="image/x-icon")

    @app.get("/health")
    def health():
        tables = sorted(inspect(engine).get_table_names())
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok", "service": "UniEval", "version": __version__,
                "database": "ok", "tables": tables,
                "tables_ready": all(t in tables for t in EXPECTED_TABLES)}

    @app.get("/api/meta")
    def meta():
        return {"service": "UniEval", "version": __version__,
                "read_only": read_only,
                "github": "https://github.com/lidupeng316-star/unieval"}

    @app.get("/api/providers")
    def providers():
        return {"providers": [c.public_dict() for c in get_provider_configs().values()]}

    @app.get("/api/targets")
    def list_targets():
        with session_factory() as session:
            rows = session.scalars(select(Target).order_by(Target.id)).all()
            return {"targets": [_target_dict(t) for t in rows]}

    @app.post("/api/targets", status_code=201)
    def create_target(body: TargetCreate):
        if body.type == "http_api" and not body.base_url:
            raise HTTPException(422, "http_api target requires base_url")
        with session_factory() as session:
            if session.scalar(select(Target).where(Target.name == body.name)):
                raise HTTPException(409, f"target already exists: {body.name}")
            row = Target(name=body.name, type=body.type, base_url=body.base_url,
                         model=body.model, prompt_version=body.prompt_version,
                         config_json=body.config)
            session.add(row)
            session.commit()
            session.refresh(row)
            return _target_dict(row)

    @app.post("/api/targets/{target_id}/invoke")
    async def invoke_target(target_id: int, body: InvokeRequest):
        with session_factory() as session:
            row = session.get(Target, target_id)
            if row is None:
                raise HTTPException(404, "target not found")
            target = build_target(row)
        try:
            return await target.invoke(body.model_dump())
        except TargetError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.post("/api/mock/chat")
    async def mock_chat(body: InvokeRequest):
        return await MockTarget().invoke(body.model_dump())

    @app.get("/api/datasets")
    def list_datasets():
        with session_factory() as session:
            rows = session.scalars(select(Dataset).order_by(Dataset.id)).all()
            return {"datasets": [_dataset_dict(d) for d in rows]}

    @app.post("/api/datasets", status_code=201)
    def create_dataset(body: DatasetCreate):
        with session_factory() as session:
            dup = session.scalar(select(Dataset).where(
                Dataset.name == body.name, Dataset.version == body.version))
            if dup:
                raise HTTPException(409, f"dataset already exists: {body.name} {body.version}")
            row = Dataset(name=body.name, version=body.version, description=body.description)
            session.add(row)
            session.commit()
            session.refresh(row)
            return _dataset_dict(row)

    @app.post("/api/datasets/builtin/{name}")
    def import_builtin_dataset(name: str):
        """Idempotent builtin import: uniserve-core (246) / vehicle-voice-nav (28)."""
        try:
            version, description, cases, errors = load_builtin(name)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(500, str(exc)) from exc
        with session_factory() as session:
            row = session.scalar(select(Dataset).where(
                Dataset.name == name, Dataset.version == version))
            if row is None:
                row = Dataset(name=name, version=version, description=description)
                session.add(row)
                session.commit()
                session.refresh(row)
            result = import_cases(session, row, cases)
            result["errors"] = errors
            result["dataset_id"] = row.id
            return result

    def _get_dataset(session, dataset_id: int) -> Dataset:
        row = session.get(Dataset, dataset_id)
        if row is None:
            raise HTTPException(404, "dataset not found")
        return row

    @app.get("/api/datasets/{dataset_id}")
    def get_dataset(dataset_id: int):
        with session_factory() as session:
            return _dataset_dict(_get_dataset(session, dataset_id))

    @app.post("/api/datasets/{dataset_id}/import")
    def import_dataset_cases(dataset_id: int, body: ImportRequest):
        cases, errors = parse_cases(body.content, body.format)
        with session_factory() as session:
            row = _get_dataset(session, dataset_id)
            result = import_cases(session, row, cases, replace=body.replace)
            result["errors"] = errors
            return result

    @app.post("/api/datasets/{dataset_id}/import-file")
    async def import_dataset_file(dataset_id: int, file: UploadFile = File(...),
                                  replace: bool = Query(default=False)):
        suffix = Path(file.filename or "").suffix.lower().lstrip(".")
        fmt = {"jsonl": "jsonl", "json": "json", "csv": "csv"}.get(suffix)
        if not fmt:
            raise HTTPException(422, "file must end in .jsonl, .json or .csv")
        content = (await file.read()).decode("utf-8")
        cases, errors = parse_cases(content, fmt)
        with session_factory() as session:
            row = _get_dataset(session, dataset_id)
            result = import_cases(session, row, cases, replace=replace)
            result["errors"] = errors
            return result

    @app.get("/api/datasets/{dataset_id}/cases")
    def list_cases(dataset_id: int, suite: str | None = None, tag: str | None = None,
                   q: str | None = None, limit: int = Query(default=50, le=500),
                   offset: int = 0):
        with session_factory() as session:
            _get_dataset(session, dataset_id)
            rows = session.scalars(select(EvalCase).where(
                EvalCase.dataset_id == dataset_id).order_by(EvalCase.id)).all()
            if suite:
                rows = [r for r in rows if r.suite == suite]
            if tag:
                rows = [r for r in rows if tag in (r.tags_json or [])]
            if q:
                rows = [r for r in rows if q in r.case_key or q in r.note
                        or q in json.dumps(r.input_json or {}, ensure_ascii=False)]
            total = len(rows)
            page = rows[offset:offset + limit]
            return {"total": total, "cases": [case_to_dict(r) for r in page]}

    @app.get("/api/datasets/{dataset_id}/export")
    def export_dataset(dataset_id: int, format: str = Query(default="jsonl")):
        with session_factory() as session:
            row = _get_dataset(session, dataset_id)
            rows = session.scalars(select(EvalCase).where(
                EvalCase.dataset_id == dataset_id).order_by(EvalCase.id)).all()
            try:
                content = export_cases(rows, format)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            media = {"jsonl": "application/x-ndjson", "json": "application/json",
                     "csv": "text/csv"}[format]
            return PlainTextResponse(content, media_type=media, headers={
                "Content-Disposition":
                    f'attachment; filename="{row.name}-{row.version}.{format}"'})

    def _run_dict(r: Run) -> dict:
        return {"id": r.id, "name": r.name, "status": r.status,
                "dataset_id": r.dataset_id, "target_id": r.target_id,
                "config": r.config_json or {}, "metrics": r.metrics_json or {},
                "gate": r.gate_json or {},
                "snapshot": r.snapshot_json or None,
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None}

    @app.get("/api/runs")
    def list_runs():
        with session_factory() as session:
            rows = session.scalars(select(Run).order_by(Run.id.desc()).limit(50)).all()
            return {"runs": [_run_dict(r) for r in rows]}

    @app.post("/api/runs", status_code=201)
    async def start_run(body: RunCreate, wait: bool = Query(default=False)):
        with session_factory() as session:
            dataset = session.get(Dataset, body.dataset_id)
            target = session.get(Target, body.target_id)
            if dataset is None or target is None:
                raise HTTPException(404, "dataset or target not found")
            try:
                run = create_run(session, dataset=dataset, target=target, name=body.name,
                                 config={"concurrency": body.concurrency,
                                         "timeout_s": body.timeout_s,
                                         "retries": body.retries,
                                         "suites": body.suites, "limit": body.limit, "judge": body.judge})
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            run_id = run.id
        if wait:
            await execute_run(session_factory, run_id)
        else:
            asyncio.create_task(execute_run(session_factory, run_id))
        with session_factory() as session:
            return _run_dict(session.get(Run, run_id))

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: int):
        with session_factory() as session:
            run = session.get(Run, run_id)
            if run is None:
                raise HTTPException(404, "run not found")
            return _run_dict(run)

    @app.post("/api/runs/{run_id}/resume")
    async def resume_run(run_id: int, wait: bool = Query(default=False)):
        with session_factory() as session:
            if session.get(Run, run_id) is None:
                raise HTTPException(404, "run not found")
        if wait:
            await execute_run(session_factory, run_id, resume=True)
        else:
            asyncio.create_task(execute_run(session_factory, run_id, resume=True))
        with session_factory() as session:
            return _run_dict(session.get(Run, run_id))

    @app.post("/api/runs/{run_id}/judge")
    def judge_existing_run(run_id: int):
        try:
            return judge_run(session_factory, run_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/api/runs/{run_id}/results")
    def list_results(run_id: int, status: str | None = None, suite: str | None = None,
                     limit: int = Query(default=100, le=2000), offset: int = 0):
        with session_factory() as session:
            if session.get(Run, run_id) is None:
                raise HTTPException(404, "run not found")
            rows = session.scalars(select(Result).where(
                Result.run_id == run_id).order_by(Result.id)).all()
            if status:
                rows = [r for r in rows if r.status == status]
            if suite:
                rows = [r for r in rows if r.suite == suite]
            total = len(rows)
            page = rows[offset:offset + limit]
            run = session.get(Run, run_id)
            cases = {c.id: c for c in session.scalars(select(EvalCase).where(
                EvalCase.dataset_id == run.dataset_id))} if run.dataset_id else {}
            def _row(r):
                view = result_case_view(r, cases.get(r.case_id),
                                        bool(run.snapshot_json))
                return {"id": r.id, "case_id": r.case_key, "suite": r.suite,
                        "status": r.status, "input": r.input_json or {},
                        "output": r.output_json or {}, "judge": r.judge_json or {},
                        "failure_category": r.failure_category,
                        "latency_ms": r.latency_ms,
                        "expect": view["expect"], "tags": view["tags"],
                        "note": view["note"], "expect_source": view["source"]}
            return {"total": total, "results": [_row(r) for r in page]}

    @app.get("/api/runs/{run_id}/report")
    def get_report(run_id: int):
        with session_factory() as session:
            run = session.get(Run, run_id)
            if run is None:
                raise HTTPException(404, "run not found")
            return build_report(session, run)

    @app.get("/api/runs/{run_id}/report.md")
    def get_report_markdown(run_id: int):
        with session_factory() as session:
            run = session.get(Run, run_id)
            if run is None:
                raise HTTPException(404, "run not found")
            return PlainTextResponse(
                report_markdown(build_report(session, run)),
                media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition":
                         f'attachment; filename="unieval-run-{run_id}.md"'})

    return app


app = create_app()
