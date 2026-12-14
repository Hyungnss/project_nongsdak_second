r"""서버의 운영 학습 기록(TBL_MODEL_RUN)을 이 PC 의 MLflow 로 가져온다.

  uv run --group ml python -m ml.import_production [--ssh AWS_HG] [--dry-run]

서버에는 MLflow 가 없다 (메모리 1.9GB). 매주 학습(`collector/train.py`)은 게이트 결과를 TBL_MODEL_RUN 에 한 줄씩 남기니,
그 표를 ssh 로 읽어(읽기만 한다) MLflow 실험 `price-production-<market>` 에 학습 한 번 = run 하나로 넣는다.
실험(`price-baseline-*` · `price-ledger-*` …)과 같은 화면에서 운영 모델의 게이트 점수 추이를 볼 수 있다.

- 점수는 게이트 기간(학습에서 떼어 둔 최근 8주) 점수다. 실험의 검증 · 시험 기간 점수와 기간이 달라 숫자를 바로 견주지 않는다.
- 여러 번 돌려도 같은 버전을 두 번 넣지 않는다 (`import_key` 태그). 매주 학습 뒤 한 번 돌리면 된다.
"""

import argparse
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "ml_runs"
REMOTE_DIR = "/srv/nongsdak"  # database/transfer.py 와 같은 곳
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
EN = {"도매": "wholesale", "소매": "retail"}

SQL = (
    "SELECT model_version, market_type, (extract(epoch FROM trained_at) * 1000)::bigint, passed, deployed, meta::text "
    "FROM tbl_model_run ORDER BY trained_at"
)


def fetch(host):
    """서버 db 컨테이너의 psql 로 표를 읽는다 (SELECT 만)."""
    inner = f'docker compose exec -T db sh -c \'exec psql -X -q -At -F "|" -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "{SQL}"\''
    r = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, f"cd {REMOTE_DIR} && {inner}"], capture_output=True, check=False
    )
    if r.returncode != 0:
        raise SystemExit(f"서버 조회 실패: {r.stderr.decode('utf-8', 'replace').strip()[-800:]}")
    rows = []
    for line in r.stdout.decode("utf-8").splitlines():
        if not line.strip():
            continue
        version, market, ts, passed, deployed, meta = line.split("|", 5)
        rows.append(
            {
                "version": version,
                "market": market,
                "ts": int(ts),
                "passed": passed == "t",
                "deployed": deployed == "t",
                "meta": json.loads(meta),
            }
        )
    return rows


def to_run(row):
    """한 줄 → (태그, 설정, 지표)."""
    m, g = row["meta"], row["meta"].get("gate", {})
    tags = {
        "import_key": f"prod:{row['version']}",
        "source": "server TBL_MODEL_RUN",
        "market": EN.get(row["market"], row["market"]),
        "model": m.get("model", ""),
        "inputs": m.get("inputs", "price"),
        "passed": str(row["passed"]),
        "deployed": str(row["deployed"]),
        "reason": g.get("reason", ""),
        "data_end": m.get("data_end", ""),
        "holdout": f"{g.get('holdout_start', '')} ~ {g.get('holdout_end', '')}",
        "champion_version": g.get("champion_version") or "",
        "period": "gate_8w",
        "mlflow.note.content": (
            f"운영 학습 {row['version']} — 데이터 {m.get('data_end')} 까지 · 게이트 {g.get('holdout_start')} ~ "
            f"{g.get('holdout_end')} (떼어 둔 8주)\n\n결과: {g.get('reason')} · "
            f"{'배포됨' if row['deployed'] else '배포 안 함'}"
            + (f" · 챔피언 {g['champion_version']}" if g.get("champion_version") else "")
        ),
    }
    params = {k: v for k, v in m.get("params", {}).items() if k != "verbose"}
    params |= {
        "market": tags["market"],
        "inputs": tags["inputs"],
        "lightgbm": m.get("lightgbm", ""),
        "n_features": len(m.get("features", [])),
        "features": ",".join(m.get("features", [])),
    }
    metrics = {
        "score": g.get("score"),
        "blend_score": g.get("blend_score"),
        "champion_score": g.get("champion_score"),
        "parity_max_diff": g.get("parity_max_diff"),
        "holdout_samples": g.get("holdout_samples"),
        "gate_train_rows": g.get("gate_train_rows"),
        "train_rows": m.get("train_rows"),
        "series": m.get("series"),
    }
    if g.get("score") is not None and g.get("blend_score") is not None:
        metrics["vs_blend"] = g["score"] - g["blend_score"]
    if g.get("score") is not None and g.get("champion_score") is not None:
        metrics["vs_champion"] = g["score"] - g["champion_score"]
    for h, v in (g.get("by_h") or {}).items():
        metrics[f"MASE_h{h}"] = v
    for h, v in (g.get("champion_by_h") or {}).items():
        metrics[f"champion_MASE_h{h}"] = v
    return tags, params, {k: float(v) for k, v in metrics.items() if v is not None}


def main():
    p = argparse.ArgumentParser(description="서버 운영 학습 기록 → 이 PC MLflow")
    p.add_argument("--ssh", default="AWS_HG", help="서버 ssh 호스트 (~/.ssh/config)")
    p.add_argument("--dry-run", action="store_true", help="몇 개를 넣을지 세기만 한다")
    a = p.parse_args()

    from mlflow.entities import Metric, Param, RunTag, ViewType  # noqa: PLC0415
    from mlflow.tracking import MlflowClient  # noqa: PLC0415

    cli = MlflowClient(tracking_uri=f"sqlite:///{(RUNS / 'mlflow.db').as_posix()}")
    rows = fetch(a.ssh)
    made = 0
    for market in sorted({r["market"] for r in rows}):
        name = f"price-production-{EN.get(market, market)}"
        e = cli.get_experiment_by_name(name)
        if e is None and a.dry_run:
            exp_id, have = None, set()
        else:
            exp_id = (
                e.experiment_id
                if e
                else cli.create_experiment(name, artifact_location=(RUNS / "artifacts" / name).resolve().as_uri())
            )
            have = {
                r.data.tags.get("import_key")
                for r in cli.search_runs([exp_id], run_view_type=ViewType.ALL, max_results=5000)
            }
        for row in (r for r in rows if r["market"] == market):
            tags, params, metrics = to_run(row)
            if tags["import_key"] in have:
                continue
            made += 1
            print(f"  {row['version']}  score {metrics.get('score', float('nan')):.4f}  {tags['reason']}")
            if a.dry_run:
                continue
            run = cli.create_run(exp_id, start_time=row["ts"], run_name=row["version"])
            rid = run.info.run_id
            cli.log_batch(
                rid,
                metrics=[Metric(k, v, row["ts"], 0) for k, v in metrics.items()],
                params=[Param(k, str(v)[:6000]) for k, v in params.items()],
                tags=[RunTag(k, str(v)) for k, v in tags.items()],
            )
            cli.log_dict(rid, row["meta"], "meta.json")
            cli.set_terminated(rid, status="FINISHED" if row["passed"] else "FAILED", end_time=row["ts"])
    print(f"새 운영 학습 run: {made}개" + (" (dry-run)" if a.dry_run else f" → {RUNS / 'mlflow.db'}"))


if __name__ == "__main__":
    main()
