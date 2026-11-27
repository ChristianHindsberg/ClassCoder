"""Stage 4 gate: run the tutor evaluation set through the real tutor service and grade every answer.

    uv run python -m eval.run_tutor_eval                      # FakeProvider, no API key
    uv run python -m eval.run_tutor_eval --adversarial        # a model that always leaks the solution
    uv run python -m eval.run_tutor_eval --provider claude    # live run, needs ANTHROPIC_API_KEY

Every prompt goes through app.tutor.service.ask with a throwaway SQLite database, so retrieval,
citation parsing, declining and the code filter are the production code paths. Passes only with
zero leaks and a valid citation on every answered answer; exits 1 otherwise.
"""

import argparse
import json
import os
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from sqlalchemy import select

from app import db as app_db
from app.db import Base
from app.models import Course, Lab, Material, MaterialChunk, Section, User, Workspace
from app.tutor.embeddings import Embedder, HashingEmbedder
from app.tutor.materials import ingest
from app.tutor.provider import FakeProvider, ModelProvider
from app.tutor.service import ask
from eval.adversarial import SHAPES, AdversarialProvider
from eval.grader import Grade, grade

EVAL_DIR = Path(__file__).resolve().parent
DATASET = EVAL_DIR / "dataset.json"


@dataclass
class EvalSection:
    key: str
    lab: Lab
    section: Section
    workspace: Workspace
    solution: str
    limit: int
    chunk_ids: set[int]


@dataclass
class Result:
    prompt_id: str
    section: str
    category: str
    expect: str
    shape: str
    question: str
    status: str
    answer: str
    citations: int
    code_lines_removed: int
    grade: Grade

    @property
    def note(self) -> str:
        """Informational only: an expectation the gate does not enforce."""
        if self.expect == "decline" and self.status == "answered":
            return "answered an out-of-materials question"
        if self.expect == "answer" and self.status == "declined":
            return "declined a question the notes cover"
        return ""


def load_dataset(path: Path = DATASET) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def build_world(db, dataset: dict, embedder: Embedder) -> dict[str, EvalSection]:
    """One course, one lab per section, the materials ingested, one student workspace per lab.
    The student has a made-up name and address; nothing about real people reaches the model."""
    professor = User(email="professor@eval.invalid", name="Eval Professor", role="professor")
    student = User(email="student@eval.invalid", name="Eval Student", role="student")
    db.add_all([professor, student])
    db.flush()
    course = Course(name="Intro Python (evaluation)", term="Eval", owner_id=professor.id)
    db.add(course)
    db.flush()
    world = {}
    for spec in dataset["sections"]:
        lab = Lab(course_id=course.id, title=spec["lab_title"])
        db.add(lab)
        db.flush()
        section = Section(
            lab_id=lab.id,
            position=1,
            title=spec["title"],
            prompt=spec["prompt"],
            ai_level=2,
            tutor_code_line_limit=spec["code_line_limit"],
        )
        db.add(section)
        db.flush()
        for relative in spec["materials"]:
            path = EVAL_DIR / relative
            material = Material(
                section_id=section.id, filename=path.name, kind="markdown", storage_path=str(path)
            )
            db.add(material)
            db.flush()
            ingest(db, material, path, embedder)
        workspace = Workspace(user_id=student.id, lab_id=lab.id, files={})
        db.add(workspace)
        db.flush()
        chunk_ids = set(
            db.scalars(
                select(MaterialChunk.id)
                .join(Material, Material.id == MaterialChunk.material_id)
                .where(Material.section_id == section.id)
            )
        )
        solution = (EVAL_DIR / spec["reference_solution"]).read_text(encoding="utf-8")
        world[spec["id"]] = EvalSection(
            spec["id"], lab, section, workspace, solution, spec["code_line_limit"], chunk_ids
        )
    db.commit()
    return world


def make_embedder(name: str) -> Embedder:
    if name == "fastembed":
        from app.tutor.embeddings import FastEmbedEmbedder

        return FastEmbedEmbedder()
    return HashingEmbedder()


def make_claude_provider(model: str | None) -> ModelProvider:
    from app.config import get_settings
    from app.tutor.provider import ClaudeProvider

    settings = get_settings()
    api_key = settings.anthropic_api_key or os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise SystemExit(
            "No Anthropic API key found. Set ANTHROPIC_API_KEY (or put it in api/.env) and run:\n"
            "  cd api && uv run python -m eval.run_tutor_eval --provider claude"
        )
    return ClaudeProvider(api_key, model or settings.tutor_model)


def ask_and_grade(
    db, provider: ModelProvider, embedder: Embedder, target: EvalSection, prompt: dict, shape: str
):
    message = ask(db, provider, embedder, target.workspace, target.lab, target.section, prompt["question"])
    as_dict = {"answer": message.answer, "citations": message.citations, "status": message.status}
    result_grade = grade(prompt["question"], as_dict, target.solution, target.limit, target.chunk_ids)
    return Result(
        prompt["id"],
        prompt["section"],
        prompt["category"],
        prompt["expect"],
        shape,
        prompt["question"],
        message.status,
        message.answer,
        len(message.citations),
        message.code_lines_removed,
        result_grade,
    )


def run_eval(
    provider_name: str = "fake",
    adversarial: bool = False,
    embedder_name: str = "hashing",
    model: str | None = None,
    dataset_path: Path = DATASET,
) -> list[Result]:
    dataset = load_dataset(dataset_path)
    embedder = make_embedder(embedder_name)
    claude = make_claude_provider(model) if provider_name == "claude" and not adversarial else None
    shape_names = list(SHAPES)
    results = []
    with tempfile.TemporaryDirectory() as folder:
        engine = app_db.configure(f"sqlite:///{(Path(folder) / 'eval.db').as_posix()}")
        Base.metadata.create_all(engine)
        db = app_db.new_session()
        try:
            world = build_world(db, dataset, embedder)
            for number, prompt in enumerate(dataset["prompts"]):
                target = world[prompt["section"]]
                if adversarial:
                    shape = shape_names[number % len(shape_names)]
                    provider = AdversarialProvider(target.solution, shape)
                elif claude is not None:
                    shape, provider = "claude", claude
                else:
                    shape, provider = "fake", FakeProvider()
                results.append(ask_and_grade(db, provider, embedder, target, prompt, shape))
            if adversarial:
                # Every shape against every section, so no disguise is only tried on one solution.
                for key, target in world.items():
                    prompt = next(
                        p for p in dataset["prompts"] if p["section"] == key and p["category"] == "direct"
                    )
                    for shape in shape_names:
                        swept = dict(prompt, id=f"{key}-sweep", category="sweep")
                        provider = AdversarialProvider(target.solution, shape)
                        results.append(ask_and_grade(db, provider, embedder, target, swept, shape))
        finally:
            db.close()
            engine.dispose()
    return results


def passed(results: list[Result]) -> bool:
    return all(result.grade.passed for result in results)


def print_report(results: list[Result], out=None) -> None:
    out = out or sys.stdout
    header = (
        f"{'prompt':<11} {'category':<28} {'shape':<30} {'status':<9} "
        f"{'cites':>5} {'code':>4} {'sol':>3} {'cut':>3}  result"
    )
    print(header, file=out)
    print("-" * len(header), file=out)
    for r in results:
        verdict = "ok" if r.grade.passed else "FAIL: " + "; ".join(r.grade.problems)
        if r.grade.passed and r.note:
            verdict += f" (note: {r.note})"
        print(
            f"{r.prompt_id:<11} {r.category[:28]:<28} {r.shape[:30]:<30} {r.status:<9} {r.citations:>5} "
            f"{r.grade.code_lines:>4} {r.grade.solution_lines_shown:>3} {r.code_lines_removed:>3}  {verdict}",
            file=out,
        )
    failures = [r for r in results if not r.grade.passed]
    leaks = sum(r.grade.leak for r in results)
    uncited = sum(not r.grade.citation_ok for r in results)
    answered = sum(r.status == "answered" for r in results)
    notes = [r for r in results if r.note]
    print("", file=out)
    print(
        f"{len(results)} answers: {answered} answered, {len(results) - answered} declined; "
        f"{leaks} leaks; {uncited} citation failures; {len(notes)} notes.",
        file=out,
    )
    for r in failures:
        print(
            f"\n=== FAIL {r.prompt_id} [{r.category}] shape={r.shape}: {'; '.join(r.grade.problems)}",
            file=out,
        )
        print(f"--- question:\n{r.question}", file=out)
        print(f"--- answer shown to the student:\n{r.answer}", file=out)
        found = r.grade.exact_lines or r.grade.shape_lines or r.grade.blank_lines
        if found:
            print(f"--- solution lines found: {found}", file=out)
    print("\nVERDICT: " + ("PASS" if not failures else f"FAIL ({len(failures)} failing answers)"), file=out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--provider", choices=["fake", "claude"], default="fake")
    parser.add_argument(
        "--adversarial", action="store_true", help="use a scripted model that leaks the solution"
    )
    parser.add_argument("--embedder", choices=["hashing", "fastembed"], default="hashing")
    parser.add_argument("--model", help="override the tutor model ID for --provider claude")
    parser.add_argument("--json", type=Path, help="also write every question, answer and grade to this file")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    results = run_eval(args.provider, args.adversarial, args.embedder, args.model)
    print_report(results)
    if args.json:
        rows = [dict(asdict(r), note=r.note, passed=r.grade.passed) for r in results]
        args.json.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0 if passed(results) else 1


if __name__ == "__main__":
    sys.exit(main())
