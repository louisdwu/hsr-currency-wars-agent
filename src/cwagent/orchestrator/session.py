"""组装一局对局:模型、知识、记忆、记录目录。CLI 和网页都从这里启动。"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from pathlib import Path

from .. import paths, proc
from ..brain.screen_agent import ScreenAgent, load_rules
from ..config import AppConfig, ConfigError, Effort, ModelEndpoint
from ..knowledge.companions import CompanionBook
from ..knowledge.equipment import EquipmentBook
from ..knowledge.guides import Guide, GuideAdvisor
from ..knowledge.index import NameIndex
from ..llm.external import EXTERNAL
from ..memory import MemoryStore
from ..vision.board import Portraits
from ..vision.ocr import Ocr
from . import cleanup, play_lock
from .loop import Runner, RunOptions, Trace


def load_portraits() -> Portraits | None:
    """头像库:知识库里的角色名 + 模板图。知识库没同步时返回 None(不识别阵容)。"""
    import sqlite3

    db = paths.knowledge_db()
    if not db.exists():
        return None
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        names = dict(con.execute("SELECT id, name FROM roles"))
    finally:
        con.close()
    return Portraits(paths.templates_dir(), names)


def endpoints(cfg: AppConfig, model: str | None, effort: Effort | None = None) -> dict[str, ModelEndpoint]:
    """各决策层用哪个模型。指定了模型(网页上选的)时,备战、战略、三选一都用它,便于对比模型;
    没指定时按 config.yaml 的 roles。导航层配置了就用配置的(找路不需要强模型)。
    选外部 agent 时所有决策都交给它(用户可能根本没配 API)。
    effort(开局时选的思考强度)覆盖备战、战略、三选一的档案设置,导航层仍按它自己的档案。"""
    if model == EXTERNAL:
        return {"default": ModelEndpoint(name=EXTERNAL, format="external")}
    main = cfg.endpoint(model) if model else cfg.role_endpoint("tactical")
    out = {"default": main}
    if not model:
        for role in ("strategic", "chooser"):
            if getattr(cfg.roles, role):
                out[role] = cfg.endpoint(getattr(cfg.roles, role))
    if effort:
        out = {k: v.model_copy(update={"reasoning_effort": effort}) for k, v in out.items()}
    if cfg.roles.navigator:
        out["navigator"] = cfg.endpoint(cfg.roles.navigator)
    return {role: endpoint.model_copy(update={"session_id": main.session_id}) for role, endpoint in out.items()}


def load_equipment() -> EquipmentBook | None:
    """装备知识(配方、攻略统计)和图标。知识库没同步时返回 None(不识别装备)。"""
    if not paths.knowledge_db().exists() or not (paths.templates_dir() / "equipment").exists():
        return None
    return EquipmentBook(paths.knowledge_db())


def load_guides() -> GuideAdvisor | None:
    """攻略(按局面挑方向用)。知识库没同步时返回 None。"""
    if not paths.knowledge_db().exists():
        return None
    return GuideAdvisor(paths.knowledge_db())


def find_guide(key: str, guides: GuideAdvisor | None = None) -> Guide:
    """开局指定的攻略(id、编号或标题)。和「允许查攻略」无关:关掉查攻略也能指定一篇照着打。"""
    book = guides or load_guides()
    g = book.find(key) if book else None
    if g is None:
        raise ConfigError(f"找不到攻略 {key}:知识库还没同步,或者重新同步后没有这篇了")
    return g


def optimize_system_for_profile(system: str, *, compact: bool = False, vision_mode: str = "always") -> str:
    """按模型档案的 compact_context / vision_mode 调整系统提示词（所有 LLM 模式通用）。"""
    out = system
    if compact and "## 规则卡" in out:
        compact_path = paths.root() / "src" / "cwagent" / "brain" / "prompts" / "compact_rules.md"
        if compact_path.exists():
            compact_rules = compact_path.read_text(encoding="utf-8").strip()
            if compact_rules:
                head, _ = out.split("## 规则卡", 1)
                out = f"{head.rstrip()}\n\n## 规则卡\n\n{compact_rules}"
    if vision_mode in ("auto", "off"):
        out = out.replace("每轮附当前截图。", "常规回合仅发客户端识别后的结构化文字，异常或主动 `recheck`/`zoom` 时才附截图。")
        out = out.replace("截图是一手事实,程序识别只是帮你少看几眼。", "客户端对固定 UI 的识别结果为准；若出现「认不出」会先尝试点开重识别。")
    return out


def build_runner(cfg: AppConfig, device, *, model: str | None = None, effort: Effort | None = None,
                 guide: str | None = None, trait_quest: bool = False, log=print) -> tuple[Runner, Path]:
    eps = endpoints(cfg, model, effort)
    endpoint = eps["default"]
    is_llm = endpoint.format not in ("external", "rulebot", "jade_farm", "projector_farm", "trait_quest")
    is_llm_trait_quest = bool(trait_quest and is_llm)
    enable_memories = cfg.agent.use_memories or is_llm_trait_quest
    memory_store = MemoryStore() if enable_memories else None
    memories = [m for m, _ in memory_store.all()] if memory_store is not None else []
    guides = load_guides() if (cfg.agent.use_guides or is_llm_trait_quest) else None
    assigned = find_guide(guide, guides) if guide else None
    index = NameIndex(paths.knowledge_db(), guide_stats=cfg.agent.use_guides)
    brain = ScreenAgent(eps, index, memories, load_rules(paths.root() / "knowledge" / "rules.md"), guides, assigned)
    compact = bool(getattr(endpoint, "compact_context", False))
    vision_mode = str(getattr(endpoint, "vision_mode", "always") or "always")
    if is_llm_trait_quest:
        from ..trait_quest.engine import build_llm_quest_prompt, optimize_system_for_trait_quest

        quest_prompt = build_llm_quest_prompt(compact=compact, vision_mode=vision_mode, guides=guides)
        if quest_prompt:
            brain.system = optimize_system_for_trait_quest(
                brain.system,
                quest_prompt,
                use_guides=cfg.agent.use_guides,
                has_guides=guides is not None and bool(guides.guides),
                use_memories=cfg.agent.use_memories,
                has_memories=memory_store is not None and bool(memories),
                compact=compact,
                vision_mode=vision_mode,
            )
    elif is_llm:
        brain.system = optimize_system_for_profile(brain.system, compact=compact, vision_mode=vision_mode)
    # 目录名只留字母数字和 . - _(档案名可能带空格,对局记录接口不认)
    run_dir = paths.runs_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}_{re.sub(r'[^\w.-]+', '-', endpoint.name)}"
    try:
        cleanup.maybe_cleanup_daily(paths.runs_dir(), exclude=run_dir, log=log)
    except Exception:  # noqa: BLE001 - 清理失败不影响开局
        pass
    trace = Trace(run_dir)
    (run_dir / "system.md").write_text(endpoint.with_prompt(brain.system), encoding="utf-8")
    book = CompanionBook()
    ocr = Ocr(device=cfg.ocr.device, adapter=cfg.ocr.adapter)
    runner = Runner(device, brain, trace, ocr=ocr, log=log, difficulty=cfg.agent.difficulty, portraits=load_portraits(),
                    on_companion=lambda name, desc: book.record(name, desc=desc, screenshot=str(run_dir / "shots")),
                    prepare_turns=cfg.agent.max_tactical_calls_per_stage, equipment=load_equipment(),
                    guides=guides, trailblazer=cfg.agent.trailblazer_name, guide=assigned,
                    on_memories_injected=memory_store.mark_injected if memory_store is not None else None,
                    resume=cfg.agent.resume, trait_quest=trait_quest,
                    prebattle_check=cfg.agent.prebattle_check)
    trace.meta(profile=endpoint.name, model=endpoint.model, effort=endpoint.reasoning_effort,
               session_id=endpoint.session_id, ocr=ocr.backend,
               difficulty=cfg.agent.difficulty, roles={k: v.name for k, v in eps.items() if k != "default"},
               use_guides=cfg.agent.use_guides, use_memories=cfg.agent.use_memories,
               trait_quest=trait_quest or None,
               guide=f"{assigned.code} {assigned.title}" if assigned else None,
               started_at=time.strftime("%Y-%m-%d %H:%M:%S"),
               # 跑这局的进程:网页据此判断对局还在不在跑(崩溃、被结束时写不进结束时间)
               pid=os.getpid(), pid_started=proc.started(os.getpid()))
    return runner, run_dir


def run_session(runner: Runner, opts: RunOptions, *, record: bool = False, log=print,
                on_result: Callable[[str, Runner], None] | None = None) -> str:
    """跑完一局并把结果写进 meta.json。record 时整局录像,存成对局目录里的 video.mp4(录不了不影响对局)。
    on_result 在对局一停下就调用(收尾录像、写记录、生成报表之前):外部 agent 不用等录像合完声音(那局等了 2 分钟)才知道结束了。"""
    result = "error"
    recorder = None
    if record:
        from ..stream.record import Recorder

        recorder = Recorder(runner.trace.root, log=log)
        reason = recorder.start()
        if reason:
            log(f"录像:没有开始({reason})")
            runner.trace.meta(video={"error": reason})
            recorder = None
        else:
            runner.trace.meta(video=recorder.stop_info())
    try:
        result = runner.run(opts)
        if on_result is not None:
            try:
                on_result(result, runner)
            except Exception as e:  # noqa: BLE001 - 通知失败不影响收尾
                log(f"通知对局结束出错:{type(e).__name__}: {e}")
    finally:
        if recorder is not None:
            info = recorder.stop()
            log(f"录像:{runner.trace.root / info['file']}(声音 {info.get('audio')})")
            runner.trace.meta(video=info)
        runner.trace.meta(result=result, outcome=runner.outcome, ended_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                          **({"final": runner.final} if runner.final else {}))
        summary = runner.summary()
        if summary:
            runner.trace.meta(summary=summary)
        runner.trace.close()
        try:
            from ..replay import report

            log(f"报表:{report.write(runner.trace.root)}")
        except Exception as e:  # noqa: BLE001 - 报表出错不影响对局结果
            log(f"生成报表出错:{type(e).__name__}: {e}")
    log(f"结束:{result}")
    return result


def play(cfg: AppConfig, device, *, model: str | None = None, effort: Effort | None = None, max_steps: int = 600,
         guide: str | None = None, record: bool = False, log=print, stop=None, resume: bool | None = None) -> str:
    if resume is not None:
        cfg = cfg.model_copy(update={"agent": cfg.agent.model_copy(update={"resume": resume})})
    with play_lock.held():   # 网页或另一份 cwagent 正在操作游戏时不开局
        runner, run_dir = build_runner(cfg, device, model=model, effort=effort, guide=guide, log=log)
        log(f"对局记录:{run_dir}")
        opts = RunOptions(max_steps=max_steps, max_minutes=cfg.agent.max_run_minutes)
        if stop is not None:
            opts.stop = stop
        return run_session(runner, opts, record=record, log=log)
