import json
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.ai.clients import LLMUnavailableError, get_llm
from apps.parsing import extract, rules
from apps.parsing.llm_parser import llm_extract
from apps.parsing.normalize import Normalizer
from apps.parsing.services import merge
from evals.generators.synthetic import generate, to_bytes
from evals.metrics import Report


def run_eval(parser: str = "rules", n: int = 100, seed: int = 7) -> dict:
    report = Report()
    llm = get_llm() if parser != "rules" else None
    for truth in generate(n, seed):
        name, data = to_bytes(truth)
        kind = name.rsplit(".", 1)[1]
        ex = extract.extract(kind, data)
        rule = rules.parse(ex.text)
        llm_result = None
        if llm is not None:
            try:
                llm_result = llm_extract(llm, ex.text, org_id=None)
            except LLMUnavailableError:
                llm_result = None
        chosen = {"rules": rule, "llm": llm_result or rule, "merged": merge(llm_result, rule)}[
            parser
        ]
        profile = Normalizer(ex.text, ex.page_spans, date(2026, 10, 1)).run(
            chosen, parser="rules" if parser == "rules" else "merged"
        )
        report.add(truth, profile)
    return report.summary()


class Command(BaseCommand):
    help = "Evaluate resume parsing on the synthetic_v1 dataset and write a report."

    def add_arguments(self, parser):  # type: ignore[no-untyped-def]
        parser.add_argument("--parser", choices=["rules", "llm", "merged"], default="rules")
        parser.add_argument("-n", type=int, default=100)
        parser.add_argument("--seed", type=int, default=7)

    def handle(self, *args, **opts):  # type: ignore[no-untyped-def]
        summary = run_eval(opts["parser"], opts["n"], opts["seed"])
        out = Path(settings.BASE_DIR) / "evals" / "reports"
        stem = f"parsing_synthetic_v1_{opts['parser']}"
        (out / f"{stem}.json").write_text(json.dumps(summary, indent=2))
        lines = [
            f"# Parsing eval: synthetic_v1 / {opts['parser']} (n={summary['n']})",
            "",
            "| metric | value |",
            "|---|---|",
        ]
        for k, v in summary.items():
            if isinstance(v, dict) and "f1" in v:
                lines.append(f"| {k} P/R/F1 | {v['precision']} / {v['recall']} / {v['f1']} |")
            elif not isinstance(v, dict):
                lines.append(f"| {k} | {v} |")
        (out / f"{stem}.md").write_text("\n".join(lines) + "\n")
        self.stdout.write(json.dumps(summary, indent=2))
