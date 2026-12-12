import asyncio
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Annotated, Literal, override

import typer
from inspect_ai import Task
from inspect_ai.dataset import FieldSpec, Sample, json_dataset
from inspect_ai.log import EvalLog, list_eval_logs, read_eval_log
from inspect_ai.model import (
    ChatMessage,
    GenerateConfig,
    ModelAPI,
    ModelOutput,
    modelapi,
)
from inspect_ai.scorer import (
    CORRECT,
    INCORRECT,
    Score,
    Scorer,
    Target,
    accuracy,
    model_graded_qa,
    scorer,
)
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.tool import ToolChoice, ToolInfo
from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError
from pydantic.dataclasses import dataclass

CLAUDE = shutil.which("claude") or "claude"
GREEN = 0
RED = 1
UNCOVERED = 2
JUDGE_MODEL = "claude-cli/opus"
NO_MODEL = "none/none"
ANY = ConfigDict(arbitrary_types_allowed=True)
SKIP = shutil.ignore_patterns(".git", ".venv", "__pycache__", "*_cache", "logs", "traces.jsonl", "work", "dist")


@dataclass(frozen=True)
class Command:
    argv: tuple[str, ...]
    stdin: str = ""


@dataclass(frozen=True)
class Run:
    exit_code: int
    stdout: str
    stderr: str
    cwd: str
    traces: tuple[str, ...] = ()


@dataclass(frozen=True)
class Result:
    passed: bool
    reason: str


type Check = Callable[[TaskState], Awaitable[Result]]


@dataclass(frozen=True, config=ANY)
class Oracle:
    id: str
    name: str
    command: Command
    checks: tuple[Check, ...]
    target: str = ""
    description: str = ""


@dataclass(frozen=True)
class Coverage:
    missing: tuple[str, ...]
    unknown: tuple[str, ...]


RUN = TypeAdapter(Run)
DEFAULT_CONFIG = GenerateConfig()


class ClaudeCli(ModelAPI):
    def __init__(
        self,
        model_name: str,
        base_url: str | None = None,
        api_key: str | None = None,
        config: GenerateConfig = DEFAULT_CONFIG,
    ) -> None:
        super().__init__(model_name, base_url, api_key, [], config)

    @override
    async def generate(
        self,
        input: list[ChatMessage],
        tools: list[ToolInfo],
        tool_choice: ToolChoice,
        config: GenerateConfig,
    ) -> ModelOutput:
        prompt = "\n\n".join(message.text for message in input)
        done = await asyncio.to_thread(
            subprocess.run,
            (CLAUDE, "-p", "--model", self.model_name, "--tools", ""),
            input=prompt,
            capture_output=True,
            text=True,
            check=True,
        )
        return ModelOutput.from_content(model=self.model_name, content=done.stdout)


@modelapi(name="claude-cli")
def claude_cli() -> type[ModelAPI]:
    return ClaudeCli


class Offline(ClaudeCli):
    """A judge that never grades, with no model and no network: for testing the exam.

    Inspect's mockllm counts tokens with tiktoken, which downloads its encoding.
    """

    @override
    async def generate(
        self,
        input: list[ChatMessage],
        tools: list[ToolInfo],
        tool_choice: ToolChoice,
        config: GenerateConfig,
    ) -> ModelOutput:
        del input, tools, tool_choice, config
        return ModelOutput.from_content(model=self.model_name, content="offline: no grade")


@modelapi(name="offline")
def offline() -> type[ModelAPI]:
    return Offline


def ran(state: TaskState) -> Run:
    return RUN.validate_python(state.metadata["run"])


def execute(command: Command, cwd: Path, traces: Path) -> Run:
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    done = subprocess.run(
        command.argv,
        input=command.stdin,
        capture_output=True,
        text=True,
        cwd=cwd,
        env={**os.environ, "PATH": path, "UV_PROJECT_ENVIRONMENT": sys.prefix, "UV_NO_SYNC": "1"},
        check=False,
    )
    written = cwd / traces
    lines = written.read_text(encoding="utf-8").splitlines() if written.exists() else []
    return Run(done.returncode, done.stdout, done.stderr, str(cwd), tuple(lines))


def fresh(root: Path) -> Path:
    scratch = Path(tempfile.mkdtemp(prefix="exam_"))
    atexit.register(shutil.rmtree, scratch, True)
    copy = scratch / root.name
    shutil.copytree(root, copy, ignore=SKIP)
    return copy


@dataclass(frozen=True)
class ExitCode:
    code: int = 0

    async def __call__(self, state: TaskState) -> Result:
        run = ran(state)
        return Result(
            run.exit_code == self.code,
            f"exit code: expected {self.code}, actual {run.exit_code}; stderr {run.stderr[-400:]!r}",
        )


@dataclass(frozen=True)
class Matches:
    pattern: str
    stream: Literal["stdout", "stderr"] = "stdout"

    async def __call__(self, state: TaskState) -> Result:
        run = ran(state)
        text = run.stdout if self.stream == "stdout" else run.stderr
        found = re.search(self.pattern, text, re.MULTILINE) is not None
        return Result(found, f"{self.stream}: expected /{self.pattern}/, actual {text[-400:]!r}")


@dataclass(frozen=True)
class Rerun:
    command: Command
    traces: Path = Path("traces.jsonl")

    async def __call__(self, state: TaskState) -> Result:
        run = ran(state)
        again = await asyncio.to_thread(execute, self.command, Path(run.cwd), self.traces)
        same = (run.exit_code, run.stdout, run.stderr) == (
            again.exit_code,
            again.stdout,
            again.stderr,
        )
        return Result(run.exit_code == 0 and same, f"rerun: expected {run}, actual {again}")


def valid[T](schema: TypeAdapter[T], line: str) -> bool:
    try:
        schema.validate_json(line)
    except ValidationError:
        return False
    return True


def parsed[T](schema: TypeAdapter[T], line: str) -> dict[str, JsonValue]:
    if not valid(schema, line):
        return {}
    return TypeAdapter(dict[str, JsonValue]).validate_json(line)


@dataclass(frozen=True, config=ANY)
class TraceValid[T]:
    schema: TypeAdapter[T]

    async def __call__(self, state: TaskState) -> Result:
        run = ran(state)
        bad = tuple(n for n, line in enumerate(run.traces, 1) if not valid(self.schema, line))
        return Result(
            bool(run.traces) and not bad,
            f"traces: expected ≥1 line, all matching the schema; actual {len(run.traces)} lines, bad {bad}",
        )


@dataclass(frozen=True, config=ANY)
class TraceLines[T]:
    schema: TypeAdapter[T]
    expected: tuple[dict[str, JsonValue], ...]

    async def __call__(self, state: TaskState) -> Result:
        run = ran(state)
        actual = tuple(parsed(self.schema, line) for line in run.traces)
        matched = len(actual) == len(self.expected) and all(
            want.items() <= got.items() for want, got in zip(self.expected, actual, strict=True)
        )
        return Result(matched, f"traces: expected {self.expected}, actual {actual}")


@dataclass(frozen=True)
class Judge:
    rubric: str

    async def __call__(self, state: TaskState) -> Result:
        model = os.environ.get("EXAM_JUDGE_MODEL", JUDGE_MODEL)
        grade = model_graded_qa(model=model)
        score = await grade(state, Target(self.rubric))
        passed = score is not None and score.value == CORRECT
        explained = score.explanation if score is not None else "no score"
        return Result(passed, f"judge ({model}): {explained}")


def judge(rubric: str) -> Judge:
    return Judge(rubric)


@solver
def run_command(root: Path, traces: Path) -> Solver:
    async def solve(state: TaskState, generate: Generate) -> TaskState:
        del generate
        command = Command(tuple(state.metadata["argv"]), str(state.metadata["stdin"]))
        done = await asyncio.to_thread(execute, command, fresh(root), traces)
        state.metadata["run"] = RUN.dump_python(done, mode="json")
        state.output = ModelOutput.from_content(model="exam", content=done.stdout)
        return state

    return solve


@scorer(metrics=[accuracy()])
def oracle_checks(oracles: Sequence[Oracle]) -> Scorer:
    by_id = {oracle.id: oracle for oracle in oracles}

    async def score(state: TaskState, target: Target) -> Score:
        del target
        results = [await check(state) for check in by_id[str(state.sample_id)].checks]
        lines = (("PASS " if r.passed else "FAIL ") + r.reason for r in results)
        green = results and all(r.passed for r in results)
        return Score(value=CORRECT if green else INCORRECT, explanation="\n".join(lines))

    return score


def exam(
    name: str,
    oracles: Sequence[Oracle],
    root: Path,
    traces: Path = Path("traces.jsonl"),
) -> Task:
    samples = [
        Sample(
            id=oracle.id,
            target=oracle.target or oracle.id,
            description=oracle.description or oracle.name,
            input=f"{oracle.name}: {' '.join(oracle.command.argv)}",
            metadata={"argv": list(oracle.command.argv), "stdin": oracle.command.stdin},
        )
        for oracle in oracles
    ]
    return Task(
        name=name,
        dataset=samples,
        solver=run_command(root, traces),
        scorer=oracle_checks(oracles),
        model=NO_MODEL,
    )


@dataclass(frozen=True, config=ConfigDict(extra="forbid"))
class ExitSpec:
    exit_code: int


@dataclass(frozen=True, config=ConfigDict(extra="forbid"))
class MatchSpec:
    matches: str
    stream: Literal["stdout", "stderr"] = "stdout"


@dataclass(frozen=True, config=ConfigDict(extra="forbid"))
class TraceSpec:
    trace_lines: tuple[dict[str, JsonValue], ...]


@dataclass(frozen=True, config=ConfigDict(extra="forbid"))
class JudgeSpec:
    judge: str


type CheckSpec = ExitSpec | MatchSpec | TraceSpec | JudgeSpec
SPECS = TypeAdapter(tuple[CheckSpec, ...])


def checks_of[T](spec: CheckSpec, schema: TypeAdapter[T]) -> tuple[Check, ...]:
    match spec:
        case ExitSpec(exit_code=code):
            return (ExitCode(code),)
        case MatchSpec(matches=pattern, stream=stream):
            return (Matches(pattern, stream),)
        case TraceSpec(trace_lines=lines):
            return (TraceValid(schema), TraceLines(schema, lines))
        case JudgeSpec(judge=rubric):
            return (judge(rubric),)


def oracle_of[T](sample: Sample, prelude: str, schema: TypeAdapter[T]) -> Oracle:
    specs = SPECS.validate_python((sample.metadata or {}).get("checks", ()))
    script = "\n".join((prelude, sample.setup or "", str(sample.input)))
    target = sample.target if isinstance(sample.target, str) else "\n".join(sample.target)
    return Oracle(
        str(sample.id),
        sample.description or str(sample.id),
        Command(("bash", "-c", script)),
        tuple(check for spec in specs for check in checks_of(spec, schema)),
        target,
        sample.description or "",
    )


def dataset_oracles[T](samples: Path, prelude: Path, schema: TypeAdapter[T]) -> tuple[Oracle, ...]:
    head = prelude.read_text(encoding="utf-8")
    fields = FieldSpec(description="description")
    loaded = json_dataset(str(samples), fields)
    return tuple(oracle_of(s, head, schema) for s in loaded)


def judge_ids(packet: str) -> frozenset[str]:
    _, _, judge_section = packet.partition("\nJUDGE\n")
    return frozenset(re.findall(r"^\s*[*|-]\s*(O\d+)\b", judge_section, re.MULTILINE))


def coverage(packet: str, oracles: Sequence[Oracle]) -> Coverage:
    wanted = judge_ids(packet)
    have = frozenset(oracle.id for oracle in oracles)
    return Coverage(tuple(sorted(wanted - have)), tuple(sorted(have - wanted)))


def passed(log: EvalLog) -> dict[str, bool]:
    return {
        str(sample.id): any(s.value == CORRECT for s in (sample.scores or {}).values()) for sample in log.samples or []
    }


def verdict(results: dict[str, bool], gaps: Coverage) -> int:
    if gaps.missing or gaps.unknown:
        return UNCOVERED
    if results and all(results.values()):
        return GREEN
    return RED


def evaluate(task: Callable[[], Task], root: Path) -> EvalLog:
    logs = root / "logs"
    subprocess.run(
        (
            sys.executable,
            "-m",
            "inspect_ai",
            "eval",
            f"{root / 'exam.py'}@{task.__name__}",
            "--log-dir",
            str(logs),
            "--display",
            "none",
        ),
        cwd=root,
        check=True,
    )
    newest = max(list_eval_logs(str(logs)), key=lambda info: info.mtime or 0)
    return read_eval_log(newest)


def cli(task: Callable[[], Task], oracles: Sequence[Oracle], root: Path) -> typer.Typer:
    app = typer.Typer(add_completion=False)
    packet_md = root / "packet.md"

    @app.command()
    def cover(packet: Annotated[Path, typer.Option()] = packet_md) -> None:
        gaps = coverage(packet.read_text(encoding="utf-8"), oracles)
        typer.echo(json.dumps({"missing": gaps.missing, "unknown": gaps.unknown}))
        raise typer.Exit(UNCOVERED if gaps.missing or gaps.unknown else GREEN)

    @app.command()
    def run(packet: Annotated[Path, typer.Option()] = packet_md) -> None:
        gaps = coverage(packet.read_text(encoding="utf-8"), oracles)
        results = passed(evaluate(task, root))
        typer.echo(json.dumps(results))
        raise typer.Exit(verdict(results, gaps))

    return app
