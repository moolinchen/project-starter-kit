#!/usr/bin/env python3
"""Optional local quality gates. Python 3.9+, standard library only.

Use it through `python3 management/cli.py quality ...`. Running this file
directly (`quality.py [level] [--run]`) is kept for the 1.1 preview docs.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

LEVELS = ("quick", "verify", "release")
ROOT = Path(__file__).resolve().parent.parent
SHARED = "management/quality.json"        # committed: commands shared by people and AI
LOCAL = "management/quality.local.json"   # git-ignored: this machine's programs / extra steps
STATE = "management/quality.state.json"   # git-ignored, machine-written: human approval
HEAD_BYTES, TAIL_BYTES = 1024, 3072
EXIT_PASS, EXIT_FAIL, EXIT_CONFIG, EXIT_PENDING = 0, 1, 2, 3
CLI = "python3 management/cli.py quality"
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|API_?KEY|PRIVATE_?KEY|CREDENTIAL|AUTH(?!OR)", re.I)
SECRET_VALUE = re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[A-Za-z0-9_-]{20,}"
                          r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
NPM_SCRIPTS = (("lint", "quick"), ("typecheck", "verify"), ("type-check", "verify"),
               ("test", "verify"), ("build", "release"))


# ---------- configuration ----------
def read_json(root, rel):
    path = root / rel
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError(rel + ": symlink is not allowed")
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise ValueError(rel + ": schemaVersion must be 1")
    return data


def checked_dir(root, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("cwd must be a project-relative path")
    path = Path(value.replace("\\", "/"))
    if path.is_absolute() or path.drive or ":" in value or ".." in path.parts:
        raise ValueError("cwd must stay inside the project: " + value)
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("symlink cwd is not allowed: " + value)
    if current.exists() and (not current.is_dir() or not current.resolve().is_relative_to(root)):
        raise ValueError("cwd is not a project directory: " + value)
    return path.as_posix(), current


def parse_step(root, step, source):
    if not isinstance(step, dict):
        raise ValueError(source + ": step must be an object")
    name, level, argv = step.get("name"), step.get("level"), step.get("argv")
    timeout = step.get("timeout", 120)
    if not isinstance(name, str) or not name or len(name) > 80:
        raise ValueError(source + ": step name must be 1..80 characters")
    if level not in LEVELS:
        raise ValueError(f"{source}: {name}: level must be quick, verify or release")
    if not isinstance(argv, list) or not argv or any(
            not isinstance(a, str) or not a or "\0" in a for a in argv):
        raise ValueError(f"{source}: {name}: argv must be a list of nonempty strings")
    if type(timeout) is not int or not 1 <= timeout <= 3600:
        raise ValueError(f"{source}: {name}: timeout must be 1..3600 seconds")
    cwd, directory = checked_dir(root, step.get("cwd"))
    return {"name": name, "level": level, "argv": argv, "cwd": cwd, "timeout": timeout,
            "dir": directory, "source": source}


def load(root):
    """Shared steps first, then this machine's extra steps. None = not enabled."""
    shared, local = read_json(root, SHARED), read_json(root, LOCAL)
    if shared is None and local is None:
        return None
    if shared and "programs" in shared:
        raise ValueError(SHARED + ": programs belong in " + LOCAL)
    programs = (local or {}).get("programs", {})
    if not isinstance(programs, dict) or any(
            not isinstance(v, str) or not v or "\0" in v for v in programs.values()):
        raise ValueError(LOCAL + ": programs must map names to program paths")
    steps = []
    for source, data in ((SHARED, shared), (LOCAL, local)):
        raw = (data or {}).get("steps", [])
        if not isinstance(raw, list):
            raise ValueError(source + ": steps must be an array")
        steps += [parse_step(root, s, source) for s in raw]
    names = [s["name"] for s in steps]
    if len(names) != len(set(names)):
        raise ValueError("step names must be unique across quality.json and quality.local.json")
    return {"steps": steps, "programs": programs}


def fingerprint(config):
    keys = ("name", "level", "cwd", "argv", "timeout")
    body = {"steps": [{k: s[k] for k in keys} for s in config["steps"]],
            "programs": config["programs"]}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def is_approved(root, config):
    state = read_json(root, STATE) or {}
    approved = state.get("approved")
    return isinstance(approved, dict) and approved.get("fingerprint") == fingerprint(config)


def program(step, programs):
    exe = programs.get(step["argv"][0], step["argv"][0])
    if "/" in exe or "\\" in exe:
        path = Path(exe) if Path(exe).is_absolute() else step["dir"] / exe
        return str(path) if path.is_file() else None
    return shutil.which(exe)


def describe(step, programs):
    item = {k: step[k] for k in ("name", "level", "cwd", "argv", "timeout")}
    item["program"] = program(step, programs)
    item["cwdExists"] = step["dir"].is_dir()
    if step["source"] == LOCAL:
        item["localOnly"] = True
    return item


def ordered(steps, level):
    tiers = LEVELS[:LEVELS.index(level) + 1]
    selected = [s for tier in tiers for s in steps if s["level"] == tier]
    missing = [t for t in tiers if not any(s["level"] == t for s in selected)]
    return selected, missing


# ---------- plan / run ----------
def prepare(root, level):
    root = Path(root).resolve()
    config = load(root)
    if config is None:
        return root, None, {"status": "not-configured", "level": level,
                            "next": f"未启用质量检查。需要时运行 {CLI} init 生成草稿"}
    selected, missing = ordered(config["steps"], level)
    steps = [describe(s, config["programs"]) for s in selected]
    approved = is_approved(root, config)
    if missing:
        hint = f"在 {SHARED} 补充 {'/'.join(missing)} 级步骤"
        covered = [t for t in LEVELS[:LEVELS.index(level)] if t not in missing]
        if covered and covered == list(LEVELS[:len(covered)]):
            hint += f"，或改跑 {covered[-1]}"
    elif any(not s["cwdExists"] or not s["program"] for s in steps):
        hint = "有步骤的目录或程序不存在，先修正配置（本机路径写在 quality.local.json 的 programs）"
    elif not approved:
        hint = f"命令尚未经人批准：请人在终端运行 {CLI} approve"
    else:
        hint = f"{CLI} run {level}"
    plan = {"status": "plan", "level": level, "approved": approved,
            "missingLevels": missing, "steps": steps, "next": hint}
    return root, (config, selected), plan


def plan(root, level):
    _, loaded, result = prepare(root, level)
    return result, EXIT_PENDING if loaded else EXIT_CONFIG


def run(root, level):
    root, loaded, result = prepare(root, level)
    if not loaded:
        return result, EXIT_CONFIG
    config, selected = loaded
    names = [s["name"] for s in selected]
    if result["missingLevels"]:
        return dict(result, status="incomplete", steps=[], notRun=names), EXIT_CONFIG
    missing_dirs = [s["cwd"] for s in selected if not s["dir"].is_dir()]
    if missing_dirs:
        return {"status": "configuration-error", "level": level,
                "error": "cwd missing: " + ", ".join(missing_dirs)}, EXIT_CONFIG
    if not result["approved"]:
        return {"status": "needs-approval", "level": level, "notRun": names,
                "next": result["next"]}, EXIT_PENDING
    secrets = sorted({v for k, v in os.environ.items() if SECRET_NAME.search(k) and len(v) >= 6},
                     key=len, reverse=True)
    env = dict(os.environ, NO_COLOR="1", FORCE_COLOR="0")
    results = []
    for step in selected:
        item = {"name": step["name"], "level": step["level"]}
        item.update(execute(step, program(step, config["programs"]), env, secrets))
        results.append(item)
        if item["status"] != "pass":
            return {"status": "failed", "level": level, "missingLevels": [], "steps": results,
                    "notRun": names[len(results):]}, EXIT_FAIL
    return {"status": "pass", "level": level, "missingLevels": [], "steps": results}, EXIT_PASS


def execute(step, exe, env, secrets):
    argv = [exe or step["argv"][0]] + step["argv"][1:]
    if os.name == "nt":
        group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        group = {"start_new_session": True}
    with tempfile.TemporaryFile() as log:
        try:
            proc = subprocess.Popen(argv, cwd=step["dir"], stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, env=env, **group)
        except OSError as exc:
            return {"status": "unavailable", "exitCode": None,
                    "output": clean(str(exc), secrets), "truncated": False}
        try:
            code = proc.wait(timeout=step["timeout"])
            status = "pass" if code == 0 else "fail"
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            status, code = "timeout", None
        except BaseException:
            kill_tree(proc)
            raise
        item = {"status": status, "exitCode": code}
        if status != "pass":
            item.update(excerpt(log, secrets))
        return item


def kill_tree(proc):
    """Stop the command and everything it started (engine builds spawn helpers)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        proc.kill()
    except OSError:
        pass
    proc.wait()


def excerpt(log, secrets):
    size = log.seek(0, 2)
    log.seek(0)
    if size <= HEAD_BYTES + TAIL_BYTES:
        raw = log.read()
    else:
        head = log.read(HEAD_BYTES)
        log.seek(size - TAIL_BYTES)
        omitted = size - HEAD_BYTES - TAIL_BYTES
        raw = head + b"\n...[%d bytes omitted]...\n" % omitted + log.read()
    return {"output": clean(raw.decode("utf-8", errors="replace"), secrets),
            "truncated": size > HEAD_BYTES + TAIL_BYTES}


def clean(text, secrets):
    """Drop colour codes and progress redraws; never hand secrets to an AI."""
    text = ANSI.sub("", text)
    text = "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))
    for value in secrets:
        text = text.replace(value, "***")
    return SECRET_VALUE.sub("***", text)


# ---------- approve / init ----------
def approve(root, confirm):
    """confirm(steps) -> True / False, or None when no human terminal is available."""
    root = Path(root).resolve()
    config = load(root)
    if config is None:
        return {"status": "not-configured", "next": f"{CLI} init"}, EXIT_CONFIG
    if not config["steps"]:
        return {"status": "incomplete", "error": "no steps to approve"}, EXIT_CONFIG
    steps = [describe(s, config["programs"]) for s in ordered(config["steps"], "release")[0]]
    if is_approved(root, config):
        return {"status": "approved", "unchanged": True, "steps": len(steps)}, EXIT_PASS
    answer = confirm(steps)
    if answer is None:
        return {"status": "needs-human", "error": "approval must be typed by a person in an "
                "interactive terminal", "next": f"请人在终端运行 {CLI} approve"}, EXIT_PENDING
    if not answer:
        return {"status": "cancelled"}, EXIT_PENDING
    fp = fingerprint(config)
    write_state(root, {"schemaVersion": 1, "approved": {
        "fingerprint": fp, "at": datetime.now().astimezone().isoformat(timespec="seconds")}})
    return {"status": "approved", "fingerprint": fp[:12], "steps": len(steps)}, EXIT_PASS


def write_state(root, data):
    path = root / STATE
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError(STATE + ": symlink is not allowed")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".quality-state-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def init_draft(root, write=True):
    """Draft quality.json only from commands the project already defines."""
    root = Path(root).resolve()
    target = root / SHARED
    if target.exists() or target.is_symlink():
        return {"status": "exists", "error": SHARED + " already exists; not overwritten",
                "next": CLI}, EXIT_CONFIG
    work = root / "30-work"
    dirs = []
    if work.is_dir() and not work.is_symlink():
        dirs = [work] + sorted(p for p in work.iterdir() if p.is_dir() and not p.is_symlink()
                               and not p.name.startswith("."))
    steps, notes = [], []
    for d in dirs:
        rel = d.relative_to(root).as_posix()
        prefix = "" if d == work else d.name[:60] + ":"
        pkg = d / "package.json"
        if pkg.is_file() and not pkg.is_symlink():
            try:
                scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}
            except (ValueError, OSError, AttributeError):
                scripts = {}
                notes.append(rel + "/package.json could not be read; skipped")
            tool = ("pnpm" if (d / "pnpm-lock.yaml").exists() else
                    "yarn" if (d / "yarn.lock").exists() else "npm")
            for script, level in NPM_SCRIPTS:
                body = scripts.get(script) if isinstance(scripts, dict) else None
                if isinstance(body, str) and "no test specified" not in body:
                    steps.append({"name": prefix + script, "level": level, "cwd": rel,
                                  "argv": [tool, "run", script],
                                  "timeout": 600 if level == "release" else 180})
        engine = ("Godot" if (d / "project.godot").is_file() else
                  "Unity" if (d / "ProjectSettings/ProjectVersion.txt").is_file() else
                  "Unreal" if any(d.glob("*.uproject")) else None)
        if engine:
            notes.append(f"{engine} project at {rel}: engine commands depend on version; add them "
                         "by hand (see the starter kit docs/质量检查-引擎预设.md)")
    draft = {"schemaVersion": 1, "steps": steps}
    if write:
        with target.open("x", encoding="utf-8") as f:
            json.dump(draft, f, ensure_ascii=False, indent=2)
            f.write("\n")
    if not steps:
        notes.append("no reusable commands found; fill in steps by hand (see management/QUALITY.md)")
    return {"status": "draft", "written": write, "path": SHARED, "steps": steps, "notes": notes,
            "next": f"检查 {SHARED} 后，请人在终端运行 {CLI} approve"}, EXIT_PASS


def config_error(exc):
    return {"status": "configuration-error", "error": str(exc)}, EXIT_CONFIG


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("level", choices=LEVELS, default="quick", nargs="?")
    parser.add_argument("--run", action="store_true", help="execute approved local commands")
    args = parser.parse_args(argv)
    try:
        result, code = (run if args.run else plan)(ROOT, args.level)
    except (ValueError, OSError) as exc:
        result, code = config_error(exc)
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
