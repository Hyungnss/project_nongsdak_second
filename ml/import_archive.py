r"""다른 기계의 실험 기록을 이 PC 의 MLflow(ml_runs/mlflow.db) 하나로 합친다.

  uv run --group ml python -m ml.import_archive [--archive ml_runs/archive/nongsdak_tune] [--dry-run]

무엇을 합치나 (2026-11-19 ~ 11-24 실험 · 12-14 #13, 장부 `exp/LOG.md` 번호)
  1. Mac Studio MLflow 의 튜닝 run (#4 · #5, price-tuning-*) — 숫자 · 설정 · 태그 · 시각을 그대로 옮긴다
  2. MLflow 없이 CSV 로만 남은 실험 (#6 ~ #13, 날씨 W1) — 표의 한 줄을 run 하나로 만든다 (price-ledger-*)
  3. Optuna 자동 튜닝 240번의 시도 하나하나 (#10, price-optuna-*)
  4. 2 · 3 과 1 의 run 에 장부 설명(MLflow 화면의 Description) · 결과 파일 · 저장소 문서를 붙인다

2 · 3 은 그때 MLflow 로 기록한 것이 아니라 결과표에서 되살린 것이다. 그래서 모든 run 에 `restored=장부에서 복원` ·
`source_file` 태그를 달고, 시각은 그 결과 파일이 만들어진 시각으로 둔다.
여러 번 돌려도 같은 run 을 두 번 만들지 않는다 (`import_key` 태그로 확인).
"""

import argparse
import ast
import csv
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "ml_runs"
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
EN = {"도매": "wholesale", "소매": "retail"}

# 장부 번호 · 제목 · 기간 · 결과 파일 (시장별)
# period: valid = 검증 2022-10-15 ~ 2024-10-14 · valid_y2 = 검증 뒤 1년 (2023-10-15 ~) · test = 시험 2024-10-15 ~ 2026-10-15
LEDGER = [
    (
        "6",
        "LightGBM + blend 섞기",
        "valid",
        "기각",
        {"wholesale": ["A_mix_wholesale.csv"], "retail": ["A_mix_retail.csv", "AB_mix_retail.csv"]},
    ),
    ("7", "소매에 도매 특성 3개", "valid", "채택", {"retail": ["B_wholesale_features_retail.csv"]}),
    (
        "8",
        "모델 비교 XGBoost · Ridge · ARIMA",
        "valid",
        "기각",
        {
            "wholesale": ["compare_wholesale.csv", "compare_arima_wholesale.csv"],
            "retail": ["compare_retail.csv", "compare_retail_wh.csv", "compare_arima_retail.csv"],
        },
    ),
    (
        "9",
        "오차 분석 (운영 방법)",
        "test",
        "한계 확인",
        {"wholesale": ["error_score_wholesale.csv"], "retail": ["error_score_retail.csv"]},
    ),
    (
        "10",
        "Optuna 자동 튜닝 — 확인 창",
        "valid_y2",
        "기각",
        {"wholesale": ["tune_confirm_wholesale.csv"], "retail": ["tune_confirm_retail.csv"]},
    ),
    (
        "11",
        "앙상블",
        "valid_y2",
        "보류 (후보 E3t)",
        {"wholesale": ["ens_eval_wholesale.csv"], "retail": ["ens_eval_retail.csv"]},
    ),
    (
        "12",
        "딥러닝 MLP · N-HiTS · DeepAR · TFT",
        "valid",
        "MLP 기각 · 시계열 DL 보류",
        {
            m: [f"dl_mlp_{m}.csv"] + [f"dl_seq_{k}_{m}.csv" for k in ("nhits", "deepar", "tft")]
            for m in ("wholesale", "retail")
        },
    ),
    ("W1", "날씨 특성 (장부에 없음)", "valid", "기각", {"wholesale": ["weather_W1_wholesale.csv"]}),
    (
        "13",
        "E3t 기간별 가중 — 시험 기간 확인",
        "test",
        "기각",
        {"wholesale": ["e3t_test_wholesale.csv"], "retail": ["e3t_test_retail.csv"]},
    ),
]
# 날씨 W1 의 나눠 본 점수 → 지표 이름 (MLflow 지표 이름은 영문)
WEATHER_VIEW = {
    "전체": "",
    "1년차": "y1",
    "2년차": "y2",
    "10월(목표)": "oct",
    "여름 7~9월(목표)": "summer",
    "식량": "cat_food",
    "채소": "cat_veg",
    "특용": "cat_special",
    "과일": "cat_fruit",
    "수산": "cat_fish",
}
TEXT_COLS = {
    "market",
    "features",
    "model",
    "method",
    "kind",
    "setting",
    "exp",
    "config",
    "params",
    "view",
    "reference_ok",
    "adopt_candidate",
}


def num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def client_for(db: Path):
    from mlflow.tracking import MlflowClient  # noqa: PLC0415

    return MlflowClient(tracking_uri=f"sqlite:///{db.as_posix()}")


def experiment(cli, name, dry=False):
    e = cli.get_experiment_by_name(name)
    if e or dry:
        return e.experiment_id if e else None
    return cli.create_experiment(name, artifact_location=(RUNS / "artifacts" / name).resolve().as_uri())


def existing_keys(cli, exp_id):
    from mlflow.entities import ViewType  # noqa: PLC0415

    if exp_id is None:
        return set()
    keys, token = set(), None
    while True:
        page = cli.search_runs([exp_id], run_view_type=ViewType.ALL, max_results=1000, page_token=token)
        keys |= {r.data.tags.get("import_key") for r in page}
        token = page.token
        if not token:
            return keys


def write_run(cli, exp_id, name, ts_ms, tags, params, metrics, end_ms=None, status="FINISHED"):
    from mlflow.entities import Metric, Param, RunTag  # noqa: PLC0415

    run = cli.create_run(exp_id, start_time=ts_ms, run_name=name)
    rid = run.info.run_id
    cli.log_batch(
        rid,
        metrics=[m if isinstance(m, Metric) else Metric(m[0], m[1], ts_ms, 0) for m in metrics],
        params=[Param(k, str(v)[:6000]) for k, v in params.items()],
        tags=[RunTag(k, str(v)) for k, v in tags.items()],
    )
    cli.set_terminated(rid, status=status, end_time=end_ms or ts_ms)


# 1. Mac MLflow 튜닝 run ------------------------------------------------------------
def copy_mlflow(src_db: Path, dst, dry):
    from mlflow.entities import Metric, ViewType  # noqa: PLC0415

    src = client_for(src_db)
    made = 0
    for e in src.search_experiments():
        if e.name == "Default":
            continue
        dst_id = experiment(dst, e.name, dry)
        have = existing_keys(dst, dst_id)
        for r in src.search_runs([e.experiment_id], run_view_type=ViewType.ALL, max_results=1000):
            key = f"mac:{r.info.run_id}"
            if key in have:
                continue
            made += 1
            if dry:
                continue
            # 사용자 이름 · 원래 경로 같은 기계 정보는 옮기지 않는다
            tags = {k: v for k, v in r.data.tags.items() if k not in ("mlflow.user", "mlflow.source.name")}
            tags |= {
                "import_key": key,
                "source": "mac-studio mlflow",
                "ledger_no": {"1": "4", "2": "5"}.get(tags.get("round", ""), ""),
            }
            metrics = []
            for k in r.data.metrics:
                metrics += [Metric(k, m.value, m.timestamp, m.step) for m in src.get_metric_history(r.info.run_id, k)]
            write_run(
                dst,
                dst_id,
                r.info.run_name,
                r.info.start_time,
                tags,
                r.data.params,
                metrics,
                r.info.end_time,
                r.info.status,
            )
    return made


# 2. 결과표 → run ---------------------------------------------------------------------
def rows_to_runs(results: Path, dst, dry):
    made = 0
    for no, title, period, verdict, files in LEDGER:
        for market, names in files.items():
            exp_id = experiment(dst, f"price-ledger-{market}", dry)
            have = existing_keys(dst, exp_id)
            for fname in names:
                path = results / fname
                ts = int(path.stat().st_mtime * 1000)
                with path.open(encoding="utf-8") as f:
                    rows = list(csv.DictReader(f))
                if fname.startswith("weather_"):
                    rows = weather_rows(rows)
                for i, row in enumerate(rows):
                    key = f"ledger:{fname}:{i}"
                    if key in have:
                        continue
                    made += 1
                    if dry:
                        continue
                    model = row.get("model") or row.get("method") or ""
                    setting = row.get("setting") or row.get("config") or row.get("features") or ""
                    tags = {
                        "import_key": key,
                        "restored": "장부에서 복원",
                        "source_file": f"exp/results/{fname}",
                        "ledger_no": no,
                        "ledger_title": title,
                        "ledger_verdict": verdict,
                        "market": market,
                        "period": period,
                        "model": model,
                    }
                    for k in ("kind", "setting", "config", "features", "exp", "adopt_candidate", "reference_ok"):
                        if row.get(k):
                            tags[k] = row[k]
                    params = {"market": market, "period": period, "model": model}
                    if row.get("params"):
                        params |= {k: v for k, v in ast.literal_eval(row["params"]).items()}
                    metrics = [
                        (k, v) for k, v in ((k, num(v)) for k, v in row.items() if k not in TEXT_COLS) if v is not None
                    ]
                    run_name = f"#{no} {model}" + (f" · {setting}" if setting and setting != model else "")
                    write_run(dst, exp_id, run_name, ts, tags, params, metrics)
    return made


def weather_rows(rows):
    """날씨 W1 표는 (묶음 × 모델) 이라, 모델마다 한 줄로 모으고 묶음은 지표 이름 끝에 붙인다."""
    out = {}
    for r in rows:
        suffix = WEATHER_VIEW[r["view"]]
        o = out.setdefault(
            r["model"],
            {
                "model": r["model"],
                "market": r["market"],
                "setting": {"w0": "가격 16", "w1": "가격 16 + 전국 날씨 10"}.get(r["model"], ""),
            },
        )
        for k, v in r.items():
            if k in ("market", "view", "model"):
                continue
            o[f"{k}_{suffix}" if suffix else k] = v
    return list(out.values())


# 3. Optuna 시도 → run ----------------------------------------------------------------
def optuna_trials(results: Path, dst, dry):
    made = 0
    for market in ("wholesale", "retail"):
        exp_id = experiment(dst, f"price-optuna-{market}", dry)
        have = existing_keys(dst, exp_id)
        for model in ("lgbm", "xgb"):
            fname = f"tune_trials_{model}_{market}.csv"
            with (results / fname).open(encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    key = f"optuna:{fname}:{row['number']}"
                    if key in have:
                        continue
                    made += 1
                    if dry:
                        continue
                    from datetime import datetime  # noqa: PLC0415

                    start = int(datetime.fromisoformat(row["datetime_start"]).timestamp() * 1000)
                    end = int(datetime.fromisoformat(row["datetime_complete"]).timestamp() * 1000)
                    params = {k.removeprefix("params_"): v for k, v in row.items() if k.startswith("params_") and v}
                    if row.get("system_attrs_fixed_params"):  # 시도 0번 = base 설정
                        params = {k: v for k, v in ast.literal_eval(row["system_attrs_fixed_params"]).items()}
                    metrics = [("score", float(row["value"]))]
                    for attr, name in (("user_attrs_by_h", "MASE_h"), ("user_attrs_dir_h", "DIR_h")):
                        if row.get(attr):
                            metrics += [(f"{name}{h}", float(v)) for h, v in ast.literal_eval(row[attr]).items()]
                    if num(row.get("user_attrs_seconds")) is not None:
                        metrics.append(("seconds", float(row["user_attrs_seconds"])))
                    tags = {
                        "import_key": key,
                        "restored": "장부에서 복원",
                        "source_file": f"exp/results/{fname}",
                        "ledger_no": "10",
                        "ledger_title": "Optuna 자동 튜닝 — 찾기 창",
                        "market": market,
                        "period": "search_y1",
                        "model": model,
                        "trial": row["number"],
                        "is_base": str(row.get("user_attrs_is_base") == "True"),
                    }
                    write_run(
                        dst,
                        exp_id,
                        f"#10 {model} trial {row['number']}",
                        start,
                        tags,
                        params | {"market": market, "model": model},
                        metrics,
                        end,
                        "FINISHED" if row["state"] == "COMPLETE" else "FAILED",
                    )
    return made


# 4. 결과 파일 · 설명 붙이기 ----------------------------------------------------------
# 장부 번호마다 run 에 붙일 결과 파일 ({m} = wholesale · retail) 과 저장소 문서.
# 예측값 pkl (약 96MB) 은 붙이지 않는다 — archive 에만 둔다.
ATTACH = {
    "4": (["../../ml_runs/tune/valid_r1_{m}.csv"], "ML_LightGBM_1차튜닝.md"),
    "5": (["../../ml_runs/tune/valid_r2_{m}*.csv"], "ML_LightGBM_2차튜닝.md"),
    "6": (["A_mix_{m}.csv", "AB_mix_{m}.csv", "summary_ab.json", "run_ab.log"], "ML_도매특성.md"),
    "7": (["B_wholesale_features_{m}.csv", "summary_ab.json", "run_ab.log", "test_b.log"], "ML_도매특성.md"),
    "8": (["compare_*{m}*.csv", "compare_*{m}*.json", "compare_run.log", "compare_arima_run.log"], "ML_모델비교.md"),
    "9": (["error_*_{m}.csv", "error_summary.json", "error_run.log"], "ML_오차분석.md"),
    "10": (["tune_confirm_{m}.csv", "tune_trials_*_{m}.csv", "tune_run.log"], "ML_자동튜닝.md"),
    "11": (["ens_eval_{m}.csv", "ens_weights_{m}.json", "ens_preds_{m}.json", "ens_run.log"], "ML_앙상블.md"),
    "12": (["dl_*_{m}.csv", "dl_seq_lgbm91_{m}.json", "dl_run.log"], "ML_딥러닝.md"),
    "W1": (["weather_*W1_{m}.csv", "weather_W1_{m}.json", "weather_run.log"], None),
    "13": (["e3t_test_{m}.csv", "e3t_test_{m}.json", "e3t_run.log", "ens_weights_{m}.json"], "ML_앙상블.md"),
}


def ledger_notes(log_md: Path):
    """장부 표의 한 줄 → {번호: 설명}. MLflow 화면의 run 설명(mlflow.note.content)으로 쓴다."""
    notes = {}
    for line in log_md.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 8 and cells[0].isdigit():
            no, day, title, why, wh, rt, verdict, more = cells
            notes[no] = (
                f"장부 #{no} ({day}) {title}\n\n가설: {why}\n\n도매 (검증): {wh}\n\n소매 (검증): {rt}\n\n"
                f"결론: {verdict}\n\n자세히: {more}"
            )
    notes["W1"] = (
        "날씨 W1 (2026-11-24, 장부에 없음) — 도매 LightGBM 에 전국 평균 날씨 10열을 더함.\n\n"
        "결과: 검증 1.0687 → 1.0875 (+0.0188), 두 해 모두 나빠짐 → 기각. 10월 · 수산에서 크게 나빠짐."
    )
    return notes


def attach(results: Path, dst, dry):
    """되살린 run 과 옮긴 튜닝 run 에 결과 파일 · 문서 · 설명을 붙인다. 붙인 run 은 `artifacts_attached` 태그로 건너뛴다."""
    from mlflow.entities import ViewType  # noqa: PLC0415

    notes = ledger_notes(results.parent / "LOG.md")
    done = 0
    for name in ("price-tuning", "price-ledger", "price-optuna"):
        for m in ("wholesale", "retail"):
            e = dst.get_experiment_by_name(f"{name}-{m}")
            if e is None:
                continue
            for r in dst.search_runs([e.experiment_id], run_view_type=ViewType.ALL, max_results=1000):
                tags = r.data.tags
                no = tags.get("ledger_no", "")
                if tags.get("artifacts_attached") or not no:
                    continue
                done += 1
                if dry:
                    continue
                rid = r.info.run_id
                if no in notes and "mlflow.note.content" not in tags:
                    dst.set_tag(rid, "mlflow.note.content", notes[no])
                if name != "price-optuna" and no in ATTACH:  # Optuna 시도는 숫자만으로 충분하다
                    patterns, doc = ATTACH[no]
                    paths = [results / pat.format(m=m) for pat in patterns]
                    files = sorted({f for q in paths for f in q.parent.glob(q.name)})
                    for f in files:
                        dst.log_artifact(rid, str(f), "results")
                    if doc and (ROOT / "docs" / doc).exists():
                        dst.log_artifact(rid, str(ROOT / "docs" / doc), "docs")
                dst.set_tag(rid, "artifacts_attached", "1")
    return done


def main():
    p = argparse.ArgumentParser(description="실험 기록을 이 PC 의 MLflow 하나로 합친다")
    p.add_argument("--archive", default=str(RUNS / "archive" / "nongsdak_tune"))
    p.add_argument("--dry-run", action="store_true", help="몇 개를 만들지 세기만 한다")
    a = p.parse_args()
    arc = Path(a.archive)
    results = arc / "exp" / "results"
    dst = client_for(RUNS / "mlflow.db")
    print(f"Mac MLflow run     : {copy_mlflow(arc / 'ml_runs' / 'mlflow.db', dst, a.dry_run)}")
    print(f"결과표 → run       : {rows_to_runs(results, dst, a.dry_run)}")
    print(f"Optuna 시도 → run  : {optuna_trials(results, dst, a.dry_run)}")
    print(f"파일 · 설명 붙이기 : {attach(results, dst, a.dry_run)}")
    print("(이미 있는 run 은 세지 않음)" + (" · dry-run" if a.dry_run else f" → {RUNS / 'mlflow.db'}"))


if __name__ == "__main__":
    main()
