"""The composition root of the core process.

`NoxCore` owns the components and nothing else: it constructs them in order, connects them, and
shuts them down again. Every decision lives in the component that makes it. The boot steps
themselves are in `nox.core.boot`, one module per area, and each is a named method here - so the
order of the boot is readable in `start()` without scrolling through the twelve things it does.

The order is deliberate:

1. directories and logging, so everything after this is observable,
2. the supervisor client, before anything slow - the heartbeat has to exist, or the watchdog
   counts the boot itself as a hang,
3. the database, in a worker thread: migrations and the vector extension take seconds on a cold
   disk and are synchronous by design,
4. bus and state, then security on top of them,
5. the IPC hub and the HTTP server, so a UI can attach while the rest still comes up,
6. tools, the plugin manager, the language models, health, the assistant and the stream services,
7. the voice worker, the extensions, and finally the plugins - a plugin sees a fully booted core.

During shutdown a component that fails is logged with its name, and a component that was never
built is skipped. The two used to be indistinguishable, because every attribute only existed once
`start()` had got far enough to create it.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import nox
from nox import buildinfo
from nox.ai.base import AiProvider
from nox.ai.cloudlog import audit_recorder
from nox.ai.config import AiConfig
from nox.ai.prompting import DECIDED_PERSONALITY_BLOCK, build_system_prompt, format_facts
from nox.ai.providers.claude_code import ClaudeCodeProvider
from nox.ai.router import DefaultRouter
from nox.core.boot import transcripts
from nox.core.boot.ai import (
    ProviderCard,
    build_providers,
    build_router,
    free_gpu_for_games,
    record_coding_sessions,
)
from nox.core.boot.extensions import DEFAULT_EXTENSIONS, install_extensions, stop_extensions
from nox.core.boot.greeting import GREETING, greeting_text
from nox.core.boot.health import core_health_checks
from nox.core.boot.persistence import DbTurnStore, open_database
from nox.core.boot.recovery import announce_recovery, apply_recovery
from nox.core.boot.retention import keep_purging
from nox.core.boot.workers import (
    WorkerProcess,
    WorkerRestarter,
    WorkerSpeaker,
    WorkerSupervisor,
)
from nox.core.bus import AsyncEventBus
from nox.core.config import NoxConfig
from nox.core.events import E, Event
from nox.core.extension import ExtensionRuntime
from nox.core.feedback import Feedback
from nox.core.health import Check, HealthService
from nox.core.jobobject import JobObject
from nox.core.logging import configure_logging, get_logger, shutdown_logging
from nox.core.loopwatch import LoopWatch
from nox.core.mode_intents import ModeGate, PluginStatus
from nox.core.modes import guard_for, resume_profile, switch_mode
from nox.core.orchestrator import Orchestrator, OrchestratorConfig
from nox.core.speech_policy import SpeechPolicy
from nox.core.spoken_confirmation import SpokenConfirmation
from nox.core.state import Mode, PetFunctional, SystemLevel
from nox.core.statemgr import NoxStateManager
from nox.data.backup_files import sources_for
from nox.data.backup_service import BackupManager, BackupScheduler
from nox.data.db import Database
from nox.data.repos import (
    HealthHistoryRepository,
    SessionRepository,
    StateCheckpointRepository,
    TurnRepository,
)
from nox.data.stream_repos import (
    ChatEventRepository,
    FunkenLedgerRepository,
    StreamSessionRepository,
    ViewerRepository,
)
from nox.desktop.game_guard import GameGuard
from nox.ipc.dispatch import RequestRegistry
from nox.ipc.handlers.core import register_core_handlers
from nox.ipc.http import HttpServer, HttpSettings, create_app
from nox.ipc.overlay_tokens import OVERLAY_TOKENS_FILE, OverlayTokenStore
from nox.ipc.server import HubSettings, IpcHub
from nox.ipc.tokens import TokenStore
from nox.paths import (
    DASHBOARD_DIST,
    DEFAULTS_PATH,
    PET_DIST,
    PLUGINS_DIR,
    PROFILES_DIR,
    REPO_ROOT,
    nox_home,
)
from nox.pet.service import PetService
from nox.pet.subtitles import Subtitles
from nox.plugins.manager import (
    ORIGIN_SELF_BUILT,
    PluginManager,
    PluginManagerSettings,
    PluginState,
)
from nox.private.install import announce_unreadable_choice
from nox.security.access import AccessPolicy
from nox.security.killstate import KILL_STATE_FILE
from nox.security.killswitch import KillReport
from nox.security.model import SEALING_PROFILES
from nox.security.privacy import PRIVACY_STATE_FILE, privacy_state_for_workers
from nox.security.service import SecurityContext
from nox.settings.devices import voice_worker_request
from nox.settings.first_start import keep_microphone_closed_until_asked
from nox.skills.worker_launch import SkillWorkerLauncher, sandbox_factory_for
from nox.stream.booking import FunkenBooking
from nox.stream.funken import FunkenService
from nox.stream.outgoing import build_outgoing_guard, core_on_air
from nox.stream.responder import StreamResponder
from nox.stream.sessions import StreamSessionService
from nox.supervisor.client import SupervisorClient
from nox.tools.builtin import register_v01_tools
from nox.tools.executor import ToolExecutor
from nox.tools.registry import ToolRegistry
from nox.voice.base import Channel, TtsRequest
from nox.voice.capture_notice import CaptureNoticeSpeaker

log = get_logger(__name__)

#: How long shutdown waits for an audit write or chain walk in progress before it leaves the
#: database connection open rather than closing it underneath one.
AUDIT_QUIESCE_TIMEOUT_S = 2.0

#: Re-exported: these are the defaults `NoxCore` is constructed with, and a caller that builds a
#: core - the entry points, the tests - takes them from here rather than recomputing the layout.
__all__ = [
    "DASHBOARD_DIST",
    "DEFAULTS_PATH",
    "GREETING",
    "PET_DIST",
    "PLUGINS_DIR",
    "PROFILES_DIR",
    "REPO_ROOT",
    "NoxCore",
    "WorkerProcess",
]


#: How long the greeting waits for the voice worker to finish loading its engines before it gives
#: up and settles into a silent idle expression instead.
VOICE_READY_TIMEOUT_S = 90.0


class NoxCore:
    """Everything one running Nox consists of."""

    def __init__(
        self,
        config: NoxConfig,
        *,
        voice: bool = True,
        profiles_dir: Path = PROFILES_DIR,
        pet_dist: Path = PET_DIST,
        dashboard_dist: Path = DASHBOARD_DIST,
        worker_command: list[str] | None = None,
        extensions: bool = True,
    ) -> None:
        self.config = config
        self.voice_enabled = voice
        self.profiles_dir = profiles_dir
        self.pet_dist = pet_dist
        self.dashboard_dist = dashboard_dist
        self.worker_command = worker_command or [sys.executable, "-m", "nox.worker"]
        #: A test that installs extensions itself passes False.
        self.auto_extensions = extensions
        self.session_id = uuid.uuid4().hex
        self.stopped = asyncio.Event()
        #: False when the queued audit writer was still working when shutdown gave up on it. The
        #: writer shares the core's SQLite connection, so closing that connection while it is in
        #: there is an access violation, not an exception - see `stop()`.
        self._audit_drained = True
        #: Set by the supervisor's stop request. The entry point waits on it as well as on an OS
        #: signal, and calls `stop()` for whichever arrives first.
        self.shutdown_requested = asyncio.Event()

        # Components, in build order. Declared here so a half-booted core holds `None` rather than
        # a missing attribute - that is what `stop()` and the supervisor callbacks read.
        self.supervisor: SupervisorClient | None = None
        self.db: Database | None = None
        self.backups: BackupManager | None = None
        self.backup_scheduler: BackupScheduler | None = None
        self.bus: AsyncEventBus | None = None
        self.state: NoxStateManager | None = None
        self.security: SecurityContext | None = None
        self.tokens: TokenStore | None = None
        self.registry: RequestRegistry | None = None
        self.hub: IpcHub | None = None
        self.http: HttpServer | None = None
        self.tool_registry: ToolRegistry | None = None
        self.tool_executor: ToolExecutor | None = None
        self.plugins: PluginManager | None = None
        #: Predicates for secret names something installed at runtime declared (a self-built
        #: skill's manifest), so the Settings page may set them. Filled by `nox.skills`.
        self.secret_name_hooks: list[Callable[[str], bool]] = []
        self.ai_providers: list[AiProvider] = []
        self.router: DefaultRouter | None = None
        self.provider_card: ProviderCard | None = None
        self.health: HealthService | None = None
        self.pet: PetService | None = None
        self.subtitles: Subtitles | None = None
        self.speech_policy: SpeechPolicy | None = None
        self.sessions: SessionRepository | None = None
        self.speaker: WorkerSpeaker | None = None
        self.orchestrator: Orchestrator | None = None
        self.stream_sessions: StreamSessionService | None = None
        self.funken: FunkenService | None = None
        self.funken_booking: FunkenBooking | None = None
        self.stream_responder: StreamResponder | None = None
        self.extensions: dict[str, ExtensionRuntime] = {}

        self.job = JobObject("nox-core-workers")
        self.workers = WorkerSupervisor(
            job=self.job,
            command=self.worker_command,
            cwd=REPO_ROOT,
            hub_url=lambda: self.hub.url if self.hub is not None else "",
            data_dir=Path(config.paths.data_dir),
        )
        #: True from the first line of `start()` until `stop()` takes over, so a boot that failed
        #: half way is released like a running core.
        self._needs_stop = False
        #: A checkpoint is only written once the previous one has been read: a boot that failed
        #: before that must not overwrite it with an empty state.
        self._state_restored = False
        # True until `start()` has run to its end; the heartbeat carries it so the supervisor can
        # tell a core that is still installing from one that hangs.
        self._booting = True
        self._loop_watch: LoopWatch | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._voice_restarter: WorkerRestarter | None = None
        self._voice_watch: asyncio.Task[None] | None = None

    # ---- boot ------------------------------------------------------------------------------------

    async def start(self) -> None:
        """Build every component, in order. See the module docstring for why this order."""
        self._needs_stop = True
        self._prepare_filesystem_and_logging()
        # First, so a stall anywhere in the boot below is reported with the code that caused it.
        self._loop_watch = LoopWatch(asyncio.get_running_loop())
        self._loop_watch.start()
        self._build_supervisor_client()
        await asyncio.sleep(0)  # let the first heartbeat go out before the heavy steps
        await self._open_database()
        self._build_bus_and_state()
        await self._restore_state()
        await self._build_security()
        await self._apply_database_recovery()
        await self._build_ipc()
        self._reclaim_on_nox_os()
        self._build_tools_and_plugins()
        self._build_models()
        await self._build_health()
        await self._build_assistant_services()
        self._register_kill_switch_hooks()
        self._build_stream_services()
        self._start_text_retention()
        self._start_voice_worker()
        await self._install_extensions()
        await self._announce_started()
        await self._start_plugins()
        self._start_backups()
        self._booting = False

    def _prepare_filesystem_and_logging(self) -> None:
        paths = self.config.paths
        for directory in (paths.runtime_dir, paths.logs_dir, paths.database_dir, paths.data_dir):
            Path(directory).mkdir(parents=True, exist_ok=True)
        configure_logging(
            Path(paths.logs_dir),
            level=self.config.logging.level,
            json_file=self.config.logging.json_output,
            pii=self.config.logging.pii_filter,
            retention_days=self.config.log_retention_days,
        )
        for warning in self.config.warnings:
            log.warning("config.problem", **warning.model_dump())
        log.info(
            "core.boot",
            version=nox.__version__,
            commit=buildinfo.short_commit(),
            profile=self.config.profile_id or self.config.security.profile,
        )

    def _build_supervisor_client(self) -> None:
        """Connect to the watchdog first.

        Every step below can take seconds on a cold start, and the heartbeat has to be running
        before them, or the watchdog counts the boot as a hang.
        """
        self.supervisor = SupervisorClient.from_env(
            on_kill=self._on_supervisor_kill,
            on_stop=self._request_shutdown,
            on_restart=self._on_supervisor_restart,
            status_provider=self._supervisor_status,
            interval_s=self.config.supervisor.heartbeat_interval_s,
        )
        if self.supervisor is None:
            log.warning("supervisor.absent", note="running standalone (dev mode)")
            return
        self.supervisor.start()

    async def _open_database(self) -> None:
        path = Path(self.config.paths.database_dir) / "nox.db"
        self.backups = BackupManager(
            path,
            Path(self.config.paths.backups_dir),
            self.config.backup,
            files=sources_for(self.config),
        )
        self.db = await asyncio.to_thread(open_database, path, self.backups)
        await asyncio.to_thread(self.db.load_sqlite_vec)

    async def _apply_database_recovery(self) -> None:
        assert self.backups is not None and self.security is not None and self.state is not None
        await apply_recovery(self.backups, self.security, self.state)

    def _start_backups(self) -> None:
        """Last, so the first periodic backup never competes with the boot."""
        assert self.backups is not None
        self.backup_scheduler = BackupScheduler(self.backups)
        self.backup_scheduler.start()

    def _build_bus_and_state(self) -> None:
        assert self.db is not None
        self.bus = AsyncEventBus()
        self.state = NoxStateManager(
            self.bus,
            StateCheckpointRepository(self.db),
            checkpoint_interval_s=self.config.health.checkpoint_interval_s,
        )

    async def _restore_state(self) -> None:
        assert self.state is not None
        restored = await self.state.restore_latest()
        self._state_restored = True
        log.info("state.restored" if restored else "state.fresh")

    async def _build_security(self) -> None:
        """Build the security core, and verify the audit chain before anything can act.

        A broken chain puts Nox into safe mode rather than stopping the boot. Refusing to start
        would leave the user with no UI at all: no way to read the reason and no way to resume.
        Safe mode denies every action with a side effect, keeps the audit entry, needs the PIN to
        leave, and says on screen what happened. Carrying on as normal is the one option that is
        not available.
        """
        assert self.db is not None and self.bus is not None and self.state is not None
        await asyncio.sleep(0)
        self.security = SecurityContext.build(
            self.config,
            conn=self.db.connection,
            connection_lock=self.db.lock,
            profiles_dir=self.profiles_dir,
            bus=self.bus,
            session_id=self.session_id,
            kill_state_path=Path(self.config.paths.data_dir) / KILL_STATE_FILE,
            privacy_state_path=Path(self.config.paths.data_dir) / PRIVACY_STATE_FILE,
        )
        # Before the hub is up (it could write a privacy choice) and before this start's session.
        await keep_microphone_closed_until_asked(self)
        await self.security.killswitch.restore_privacy()
        verification = await asyncio.to_thread(self.security.verify_boot)
        resume_profile(self.security.engine, str(self.state.get("assistant.mode")))
        await self.state.update("privacy.mode", self.security.privacy.mode.value, reason="boot")
        # The restored checkpoint may be older than the last switch of private mode.
        await self.state.update(
            "privacy.private_session", self.security.privacy.private_session, reason="boot"
        )
        await self._publish_kept_choice_unreadable()
        self.security.privacy.on_unreadable_resolved = self._publish_kept_choice_unreadable
        if verification.ok:
            # A stop or panic from before this start stays until the owner resumes.
            stopped = self.security.killswitch.is_engaged()
            level = SystemLevel.SAFE_MODE if stopped else SystemLevel.RUNNING
            await self.state.update("system.level", level.value, reason="boot")
            return
        log.critical(
            "audit.chain_broken",
            first_bad_seq=verification.first_bad_seq,
            checked=verification.checked,
            note="entering safe mode; leaving it needs the PIN",
        )
        await self.security.killswitch.engage(
            "audit", f"audit chain broken at entry {verification.first_bad_seq}"
        )
        await self.state.update(
            "system.level", SystemLevel.SAFE_MODE.value, reason="audit.chain_broken"
        )

    async def _build_ipc(self) -> None:
        assert self.bus is not None
        paths = self.config.paths
        # The overlay credentials outlive this start (an OBS browser source keeps its URL), so
        # they live in the data folder, as hashes.
        self.tokens = TokenStore(
            overlay=OverlayTokenStore(Path(paths.data_dir) / OVERLAY_TOKENS_FILE)
        )
        self.tokens.write_session_token(Path(paths.runtime_dir))
        self.workers.use_tokens(self.tokens)
        # The access rule reads the security PIN from the core's gate, whenever it is asked.
        self.registry = RequestRegistry(
            AccessPolicy(gate=lambda: self.security.gate if self.security else None)
        )
        register_core_handlers(self)
        self.hub = IpcHub(
            HubSettings.from_config(self.config.ipc),
            self.tokens,
            self.registry,
            self.bus,
            Path(paths.runtime_dir),
        )
        security = self.security
        self.hub.privacy_mode = lambda: security.privacy.mode.value if security else ""
        await self.hub.start()
        self.http = HttpServer(
            create_app(
                health=self.health_json,
                state=self.state_json,
                providers=self.providers_json,
                session_token=lambda: self.tokens.session_token if self.tokens else "",
                pet_dist=self.pet_dist if self.pet_dist.exists() else None,
                dashboard_dist=self.dashboard_dist if self.dashboard_dist.exists() else None,
            ),
            HttpSettings.from_config(
                self.config.ipc, pet_dist=self.pet_dist, dashboard_dist=self.dashboard_dist
            ),
            runtime_dir=Path(paths.runtime_dir),
        )
        await self.http.start()
        log.info("ipc.ready", ws=self.hub.url, http=self.http.url)

    def _build_tools_and_plugins(self) -> None:
        """One tool catalogue shared by core and plugins, and the manager that runs them.

        The plugin manager is built here, after security and IPC exist, but started last, so a
        plugin never sees a half-built core.
        """
        assert self.security is not None and self.bus is not None and self.hub is not None
        assert self.tokens is not None and self.registry is not None
        self.tool_registry = ToolRegistry()
        self.tool_executor = ToolExecutor(
            self.tool_registry,
            self.security.engine,
            self.security.audit,
            self.bus,
            self.security.killswitch,
        )
        plugins_dir = Path(self.config.plugins.dir) if self.config.plugins.dir else PLUGINS_DIR
        self.plugins = PluginManager(
            tool_registry=self.tool_registry,
            executor=self.tool_executor,
            plugins_dir=plugins_dir,
            bus=self.bus,
            hub=self.hub,
            tokens=self.tokens,
            registry=self.registry,
            engine=self.security.engine,
            secrets=self.security.secrets,
            audit=self.security.audit,
            job=self.job,
            settings=PluginManagerSettings(enabled=list(self.config.plugins.enabled)),
            worker_command=self.worker_command,
            cwd=REPO_ROOT,
            mode=self._current_mode,
            safe_mode=self.security.killswitch.is_engaged,
            global_egress_allowlist=tuple(self.config.security.egress_allowlist),
            loopback_allowlist=tuple(self.config.security.loopback_allowlist),
            # Skills Nox built for itself and the user activated (`nox.skills`).
            extra_dirs={ORIGIN_SELF_BUILT: nox_home() / "plugins"},
            # ... which run only inside the sandbox, relayed to the hub by the core.
            sandboxed_spawner=SkillWorkerLauncher(sandbox_factory_for(self.config)),
            # The privacy state a plugin starts under, handed over on `plugin.register`.
            privacy_state=lambda: privacy_state_for_workers(
                getattr(self.security, "privacy", None)
            ),
        )
        self.plugins.register_handlers()

    def _build_models(self) -> None:
        """Every language-model client goes through the egress guard; see `nox.core.boot.ai`."""
        assert self.security is not None and self.bus is not None
        ai_config = AiConfig.from_mapping(self.config.ai.model_dump())
        self.ai_providers = build_providers(
            ai_config,
            egress=self.security.egress,
            status_source=self._health_state,
            # An empty folder of its own: no CLAUDE.md or project settings can reach the session.
            claude_workdir=Path(self.config.paths.runtime_dir) / "claude",
            recorder=audit_recorder(self.security.audit),
        )
        record_coding_sessions(
            self.bus,
            audit_recorder(self.security.audit),
            on_billed=next(
                (p.note_billed for p in self.ai_providers if isinstance(p, ClaudeCodeProvider)),
                None,
            ),
        )
        free_gpu_for_games(self.bus, self.ai_providers)
        self.router = build_router(
            self.ai_providers,
            ai_config,
            bus=self.bus,
            cloud_allowed=self.security.privacy.allows_cloud,
        )
        self.provider_card = ProviderCard(
            self.ai_providers, probe=self._probe_providers, health_entry=self._health_entry
        )

    async def _build_health(self) -> None:
        assert self.db is not None and self.bus is not None and self.state is not None
        assert self.tool_registry is not None
        self.health = HealthService(
            self.bus,
            HealthHistoryRepository(self.db),
            self._health_checks(),
            interval_s=self.config.health.check_interval_s,
            state_manager=self.state,
        )
        if self.backups is not None:
            self.health.add_check(self.backups.health_check())
        self.health.add_check(
            transcripts.health_check(
                self.config.privacy.retention.raw_transcripts_days,
                self.db,
                Path(self.config.paths.database_dir),
            )
        )
        await self.health.run_once()
        self.health.start()
        register_v01_tools(self.tool_registry, state=self.state, health=self.health)

    async def _build_assistant_services(self) -> None:
        assert self.bus is not None and self.state is not None and self.security is not None
        assert self.db is not None and self.hub is not None and self.router is not None
        config = self.config
        privacy = self.security.privacy
        self.pet = PetService(
            self.bus,
            self.state,
            quiet_hours=config.attention.quiet_hours,
            microphone_allowed=lambda: privacy.allows_capture("microphone"),
        )
        await self.pet.start()
        # Captions under the pet: off unless `pet.subtitles` is on, and the gate is in the service.
        # The game guard is the one the input modules use: processes, anti-cheat, the program in
        # front and the shell's full-screen state, read fresh and fail closed.
        game_guard = GameGuard(watched=lambda: config.sensors.game.process_names)
        self.subtitles = Subtitles(
            self.bus,
            config,
            self.state,
            privacy_mode=self._privacy_mode,
            stream_live=lambda: core_on_air(self),
            game_locked=lambda: game_guard.lock() is not None,
        )
        self.subtitles.start()
        self.speech_policy = SpeechPolicy(
            state=self.state,
            config=config,
            active_zone=self._active_zone,
            privacy_mode=self._privacy_mode,
        )
        self.sessions = SessionRepository(self.db)
        await asyncio.to_thread(
            self.sessions.create,
            self._current_mode(),
            self.security.privacy.mode.value,
            session_id=self.session_id,
        )
        guard = build_outgoing_guard(self)
        self.speaker = WorkerSpeaker(
            self.hub, lambda: self.workers.client_id("voice"), screen=guard.speech
        )
        self.orchestrator = Orchestrator(
            bus=self.bus,
            state=self.state,
            router=self.router,
            speaker=self.speaker,
            turns=DbTurnStore(
                TurnRepository(self.db),
                config.privacy.retention.raw_transcripts_days,
                older_released=lambda: transcripts.older_released(
                    Path(config.paths.database_dir),
                    fallback=config.is_fallback(transcripts.RETENTION_SETTING),
                ),
            ),
            memory_policy=self.security.privacy,
            system_prompt=self._system_prompt,
            config=OrchestratorConfig(
                default_language=config.identity.ui_language,
                channel=Channel(config.voice.channels.routing),
            ),
            session_id=self.session_id,
            facts=self._turn_facts,
            cloud_allowed=self.security.privacy.allows_cloud,
            on_conversation_end=self._end_permission_session,
        )
        self.orchestrator.screen_call = guard.tool_refusal
        self.orchestrator.screen_spoken = guard.spoken
        # Private mode may have been kept on: known before the first turn can arrive.
        self.orchestrator.private_session = lambda: privacy.private_session
        policy = self.speech_policy
        self.orchestrator.failure_may_speak = lambda: policy.may_report_failure(
            self._current_mode()
        )[0]
        feedback = Feedback(
            config=config, state=self.state, play=self._play_cue, flash=self.pet.flash
        )
        feedback.attach(self.bus)
        self.orchestrator.feedback = feedback
        self.orchestrator.mode_gate = ModeGate(
            switch=self._switch_mode,
            current_mode=self._current_mode,
            stream_plugins=self._stream_plugin_statuses,
            sealed=self._profile_sealed,
        )
        questions = SpokenConfirmation(
            engine=self.security.engine,
            turn=self.orchestrator.voice_turn_conversation,
            say=self.orchestrator.ask_aloud,
            language=lambda: self.config.identity.ui_language,
        )
        questions.attach(self.bus)
        self.orchestrator.spoken_confirmation = questions
        await self.orchestrator.start()
        notices = CaptureNoticeSpeaker(
            policy=self.speech_policy,
            speaker=self.speaker,
            language=lambda: self.config.identity.ui_language,
        )
        self.bus.subscribe(E.VOICE_CAPTURE_NOTICE, notices.on_event)

    async def _play_cue(self, cue: str) -> bool:
        ask = voice_worker_request(self)
        if ask is None:
            return False
        return bool((await ask("voice.cue", {"cue": cue})).get("ok"))

    def _end_permission_session(self, _conversation: str) -> None:
        """A conversation was discarded: "remember for this session" ends with it."""
        if self.security is not None:
            self.security.engine.end_session(reason="conversation_end")

    async def _switch_mode(self, mode: Mode) -> str:
        assert self.state is not None and self.security is not None and self.bus is not None
        guard = guard_for(self.security, self.config)
        return await switch_mode(
            self.state,
            self.security.engine,
            self.bus,
            mode,
            by="voice",
            guard=guard,
            by_person=True,  # only the mode gate calls this: the person's own words
        )

    def _profile_sealed(self) -> bool:
        """Whether the profile in force keeps cloud or memory closed; unknown counts as yes."""
        if self.security is None:
            return True
        return str(self.security.engine.active_profile().id) in SEALING_PROFILES

    def _stream_plugin_statuses(self) -> list[PluginStatus]:
        """The enabled plugins the stream profile runs, each running or with its reason."""
        if self.plugins is None:
            return []
        statuses: list[PluginStatus] = []
        enabled = set(self.config.plugins.enabled)
        for plugin_id, record in self.plugins.records().items():
            manifest = record.manifest
            if plugin_id not in enabled or manifest is None:
                continue
            if not manifest.matches_profile("stream"):
                continue
            running = record.state is PluginState.RUNNING
            failed = record.state is PluginState.FAILED
            statuses.append(PluginStatus(plugin_id, running, record.reason if failed else ""))
        return statuses

    def _register_kill_switch_hooks(self) -> None:
        """What has to stop when the kill switch fires, below the model layer."""
        assert self.security is not None and self.bus is not None
        killswitch = self.security.killswitch
        killswitch.register_stop_hook("orchestrator", self._cancel_orchestrator)
        killswitch.register_stop_hook("voice.stop", self._stop_voice_output)
        killswitch.register_stop_hook("workers.terminate", self.workers.terminate_all)
        # Every plugin is asked to stop and is then terminated. The acknowledgement window stays
        # below the kill switch's own 2 s hook budget, so the hook always finishes inside it.
        killswitch.register_stop_hook("plugins.stop", self._stop_plugins_for_kill)
        self.bus.subscribe(E.VOICE_KILL_PHRASE, self._on_kill_phrase)
        self.bus.subscribe(E.SECURITY_KILL_SWITCH, self._on_kill_event)
        self.bus.subscribe(E.IPC_CLIENT_DISCONNECTED, self._on_client_disconnected)

    def _build_stream_services(self) -> None:
        """Session lifecycle, the channel currency and the chat responder.

        Subscribed before the plugins start, so they see every stream event from the plugins' very
        first one.
        """
        assert self.db is not None and self.bus is not None and self.security is not None
        assert self.router is not None and self.tool_executor is not None
        config = self.config
        viewers = ViewerRepository(self.db)
        self.stream_sessions = StreamSessionService(
            self.bus,
            StreamSessionRepository(self.db),
            ChatEventRepository(self.db),
            config.stream.chat,
            viewers,
        )
        self.stream_sessions.start()
        self.funken = FunkenService(
            viewers,
            FunkenLedgerRepository(self.db),
            config.stream.funken,
            bus=self.bus,
            audit=self.security.audit,
        )
        self.funken_booking = FunkenBooking(
            self.bus,
            self.funken,
            viewers,
            self.tool_executor,
            config.stream.funken,
            is_session_active=self.stream_sessions.is_active,
        )
        self.funken_booking.start()
        self.stream_responder = StreamResponder(
            self.bus,
            self.router,
            self.tool_executor,
            config.stream.relevance,
            self.security.killswitch,
            facts=self._stream_facts,
            screen=self.orchestrator.screen_call if self.orchestrator is not None else None,
        )
        self.stream_responder.start()

    def _start_voice_worker(self) -> None:
        assert self.security is not None
        # Stopped: resume starts it (`ensure_voice_worker`).
        if not self.voice_enabled:
            return
        if not self.security.killswitch.is_engaged():
            self.workers.spawn("voice")
        killswitch = self.security.killswitch
        self._voice_restarter = WorkerRestarter(
            self.workers,
            "voice",
            may_start=lambda: not killswitch.is_engaged(),
            report=self._report_voice_worker,
        )
        self._voice_watch = asyncio.create_task(self._voice_restarter.run())
        self.spawn_task(self._voice_watch)

    async def _report_voice_worker(self, what: str) -> None:
        """The voice worker ended on its own (`"exited"`) or stays down (`"gave_up"`)."""
        proactive: Any = self.extensions.get("proactive")
        if proactive is not None:
            await proactive.service.notify(
                "urgent", "resources", self._voice_worker_notice(what), speak=False
            )
        if self.health is not None:
            await self.health.run_once()

    def _voice_worker_notice(self, what: str) -> str:
        german = self.config.identity.ui_language.lower().startswith("de")
        if what == "gave_up":
            return (
                "Der Sprachdienst stürzt immer wieder ab und bleibt aus. Starte Nox neu; hilft "
                "das nicht, sieh in die Protokolle."
                if german
                else "The voice service keeps stopping and stays off. Restart Nox; if that does "
                "not help, look at the logs."
            )
        return (
            "Der Sprachdienst ist abgestürzt. Nox startet ihn neu; bis dahin hört und "
            "spricht es nicht."
            if german
            else "The voice service stopped unexpectedly. Nox is starting it again; until "
            "then it neither hears nor speaks."
        )

    def _start_text_retention(self) -> None:
        """Delete expired conversation and chat text: now, then every hour until shutdown."""
        assert self.db is not None and self.security is not None
        assert self.orchestrator is not None and isinstance(self.orchestrator.turns, DbTurnStore)
        self.spawn_task(
            keep_purging(
                self.orchestrator.turns,
                self.db,
                self.security.audit,
                audit_config=self.config.security.audit,
            )
        )

    def _reclaim_on_nox_os(self) -> None:
        """Nox-OS only: if root forgot the owner (a reclaim marker on the card), every pairing,
        token and grant goes before any extension can let anyone in (`nox.noxos.claim`)."""
        from nox.noxos.claim import reclaim_on_nox_os  # noqa: PLC0415 - Nox-OS only

        reclaim_on_nox_os(self)

    async def _install_extensions(self) -> None:
        if not self.auto_extensions:
            return
        names = [
            name for name in DEFAULT_EXTENSIONS if name != "remote" or self.config.remote.enabled
        ]
        self.extensions = await install_extensions(self, names)
        if self.backups is not None:
            await announce_recovery(self.backups, self.extensions, self.config.identity.ui_language)
        assert self.db is not None
        await transcripts.announce_zero_retention(
            self.config.privacy.retention.raw_transcripts_days,
            self.db,
            Path(self.config.paths.database_dir),
            self.extensions,
            self.config.identity.ui_language,
            fallback=self.config.is_fallback(transcripts.RETENTION_SETTING),
        )

    async def _announce_started(self) -> None:
        assert self.bus is not None and self.security is not None
        killswitch = self.security.killswitch
        if killswitch.is_engaged():
            # `system.started` tells listeners to go on. Stopped, they are told to stop instead.
            killswitch.register_resume_hook("plugins.start", self._start_plugins_after_stop)
            await killswitch.reassert()
            return
        await self.bus.publish(
            Event(name=E.SYSTEM_STARTED, payload={"session_id": self.session_id})
        )
        self.spawn_task(self._greet_when_voice_ready())
        self.spawn_task(self._announce_unreadable_choice())

    async def _start_plugins_after_stop(self) -> None:
        """The plugins a stopped boot held back (a task of its own: a spawn outlasts the hook)."""
        if self.plugins is not None:
            self.spawn_task(self.plugins.rescan())

    async def _start_plugins(self) -> None:
        assert self.plugins is not None and self.health is not None
        await self.plugins.start()
        for check in self.plugins.health_checks():
            self.health.add_check(check)
        log.info("core.started", session_id=self.session_id)

    # ---- shutdown --------------------------------------------------------------------------------

    async def stop(self, reason: str = "shutdown") -> None:
        """Shut down in reverse build order.

        The supervisor allows six seconds for this. A component that was never built is skipped; a
        component that fails to stop is named in the log, because "was never there" and "would not
        go down" are different problems and used to look the same. This also runs after a boot
        that failed half way, so no step may keep the ones after it from running.
        """
        if not self._needs_stop:
            return
        self._needs_stop = False
        log.info("core.stopping", reason=reason)
        if self._voice_watch is not None:
            # First: the voice worker ends itself on `system.stopping`, which is no crash.
            self._voice_watch.cancel()
        if self.state is not None and self._state_restored:
            level = SystemLevel.STOPPING.value
            await self._release("state", self.state.update("system.level", level, reason="stop"))
        if self.bus is not None:
            await self._release("bus", self.bus.publish(Event(name=E.SYSTEM_STOPPING)))
        for task in list(self._tasks):
            task.cancel()
        if self.provider_card is not None:
            await self.provider_card.cancel()
        await stop_extensions(self.extensions)
        for name, component in self._stoppable():
            if component is None:
                continue
            try:
                await component.stop()
            except Exception as exc:  # noqa: BLE001 - one component must not block the rest
                log.warning(
                    "core.component_stop_failed",
                    component=name,
                    error=f"{type(exc).__name__}: {exc}",
                )
        await self._release("workers", self.workers.terminate_all())
        await self._close_session(reason)
        if self.tokens is not None:
            self.tokens.remove_session_token()
        if self.db is not None:
            self._close_database()
        self.job.close()
        if self._loop_watch is not None:
            self._loop_watch.stop()
        shutdown_logging()
        self.stopped.set()

    async def _release(self, component: str, step: Awaitable[Any]) -> None:
        try:
            await step
        except Exception as exc:  # noqa: BLE001 - one component must not block the rest
            log.warning(
                "core.component_stop_failed",
                component=component,
                error=f"{type(exc).__name__}: {exc}",
            )

    def _close_database(self) -> None:
        """Close the connection - unless the audit store, which shares it under its own lock, is
        still inside it. The queued writer and the health check's chain walk both run on threads;
        closing the connection while one of them is inside a statement crashes the process -
        `sqlite3` does not raise there, it faults. Leaving one connection open as the process
        exits costs nothing."""
        assert self.db is not None
        audit = self.security.audit_store if self.security is not None else None
        if audit is None:
            self.db.close()
            return
        with audit.quiesced(AUDIT_QUIESCE_TIMEOUT_S) as idle:
            if self._audit_drained and idle:
                self.db.close()
                return
        log.error(
            "core.database_left_open",
            reason="the audit store was still working; closing its connection would crash",
        )

    def _stoppable(self) -> tuple[tuple[str, Any], ...]:
        """The components with a `stop()`, in shutdown order: the reverse of how they are built."""
        return (
            ("backups", self.backup_scheduler),
            ("orchestrator", self.orchestrator),
            ("stream_responder", self.stream_responder),
            ("funken_booking", self.funken_booking),
            ("stream_sessions", self.stream_sessions),
            ("subtitles", self.subtitles),
            ("pet", self.pet),
            ("health", self.health),
            ("plugins", self.plugins),
            ("supervisor", self.supervisor),
            ("http", self.http),
            ("hub", self.hub),
        )

    async def _close_session(self, reason: str) -> None:
        """The final checkpoint, the `system.stopped` audit entry, and the session row."""
        if self.state is not None and self._state_restored:
            # The state manager is closed here rather than in `_stoppable`, because it needs its
            # final checkpoint written first and `close()` is what flushes the rest.
            try:
                await self.state.checkpoint(immediate=True, reason="shutdown")
                await self.state.close()
            except Exception as exc:  # noqa: BLE001 - a lost checkpoint must not block shutdown
                log.warning("core.state_close_failed", error=f"{type(exc).__name__}: {exc}")
        if self.security is not None:
            await self._release("privacy", self.security.privacy.flush())
            try:
                # The app session is over: no remembered grant outlives it, even in a grant store
                # that persists.
                self.security.engine.end_session(reason="shutdown")
                self.security.audit_store.append(
                    actor="system",
                    tool="core",
                    action="system.stopped",
                    target="",
                    decision="allow",
                    result="ok",
                    details={"reason": reason},
                )
            except Exception as exc:  # noqa: BLE001 - the writer still has to be stopped
                log.warning("core.shutdown_audit_failed", error=f"{type(exc).__name__}: {exc}")
            self._audit_drained = self.security.close()
            if not self._audit_drained:
                log.error("audit.pending_entries_on_shutdown")
        if self.sessions is not None:
            try:
                await asyncio.to_thread(self.sessions.end, self.session_id)
            except Exception as exc:  # noqa: BLE001 - the process is going down either way
                log.warning("core.session_close_failed", error=f"{type(exc).__name__}: {exc}")

    # ---- shared helpers --------------------------------------------------------------------------

    def spawn_task(self, coro: Awaitable[Any]) -> None:
        """Run `coro` in the background, holding a reference until it completes."""
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def ensure_voice_worker(self) -> None:
        """Spawn the voice worker if it is enabled and not running (used when resuming)."""
        if not self.voice_enabled:
            return
        if self.security is not None and self.security.killswitch.is_engaged():
            return  # stopped again while the resume was still under way
        if self.workers.exit_code("voice") is not None:
            self.workers.forget("voice")
        if self._voice_restarter is not None:
            self._voice_restarter.reset()
        if "voice" not in self.workers:
            self.workers.spawn("voice")

    def _current_mode(self) -> str:
        return str(self.state.get("assistant.mode")) if self.state is not None else ""

    def _privacy_mode(self) -> str:
        return self.security.privacy.mode.value if self.security is not None else ""

    def _active_zone(self) -> str | None:
        return self.security.privacy.active_zone if self.security is not None else None

    def _health_state(self) -> dict[str, Any]:
        return dict(self.state.get("system.health")) if self.state is not None else {}

    def _health_entry(self, name: str) -> Any:
        return self.health.current().get(name) if self.health is not None else None

    async def _probe_providers(self) -> Any:
        return await self.router.providers() if self.router is not None else []

    async def _stop_plugins_for_kill(self) -> None:
        if self.plugins is None:
            return
        panic = self.security is not None and self.security.killswitch.stopping_for_panic
        answers: dict[str, str] = {}  # this stop's own: an earlier panic answers for nothing
        try:
            await self.plugins.stop_all(
                "panic" if panic else "kill_switch", ack_timeout_s=1.5, panic_answers=answers
            )
        finally:
            if panic:
                self._report_unswitched_privacy_scene(answers.get("obs", ""))

    def _report_unswitched_privacy_scene(self, answer: str) -> None:
        """A panic for which the OBS plugin gave no `answer` - not running, or hung: say that OBS
        was not switched. A failure the plugin met itself it has reported itself."""
        if answer in ("ok", "failed") or "obs" not in self.config.plugins.enabled:
            return
        if self.plugins is None or self.bus is None:
            return
        record = self.plugins.records().get("obs")
        manifest = None if record is None else record.manifest
        scene = "" if manifest is None else str(manifest.config.get("privacy_scene", ""))
        payload = {"scene": scene, "missing": False, "panic_failed": True}
        self.spawn_task(self.bus.publish(Event(name=E.OBS_PRIVACY_SCENE_CHECKED, payload=payload)))

    def _system_prompt(self) -> str:
        """The stable part of the assistant's prompt: personality, rules, answer shape, tools.
        The facts that change per turn travel separately (`_turn_facts`)."""
        return build_system_prompt(DECIDED_PERSONALITY_BLOCK, {}, acting=True)

    def _turn_facts(self) -> str:
        return "Current facts:\n" + format_facts(self._facts(mode=None))

    def _stream_facts(self) -> dict[str, object]:
        """Facts for the chat responder's prompt.

        The same shape as the assistant's, but the mode is fixed to "stream": a chat answer is
        always in the stream persona, even while the assistant itself is in another mode.
        """
        return self._facts(mode="stream")

    def _facts(self, *, mode: str | None) -> dict[str, object]:
        now = datetime.now().astimezone()
        return {
            "mode": mode if mode is not None else self._current_mode(),
            "privacy_mode": self._privacy_mode(),
            "user": self.config.identity.user_display_name or "the user",
            # The weekday is spelled out: "morgen um 9" and "am Freitag" are only arithmetic for
            # the model when it knows which day today is, and ISO dates do not say.
            "time": f"{now.isoformat(timespec='minutes')} ({now:%A})",
        }

    # ---- health and HTTP payloads ----------------------------------------------------------------

    def _health_checks(self) -> list[Check]:
        """The core's own checks; see `nox.core.boot.health`. Extensions add theirs on install."""
        return core_health_checks(
            database=lambda: self.db,
            vault_dir=lambda: Path(self.config.paths.vault_dir),
            workers=self.workers,
            voice_enabled=self.voice_enabled,
            tokens=lambda: self.tokens,
            providers=lambda: self.ai_providers,
            secrets=lambda: self.security.secrets if self.security is not None else None,
        )

    def health_json(self) -> dict[str, Any]:
        """The `/health` body and the `health.get` response.

        `ws_port` is published here so a page this core serves can find the hub instead of guessing:
        the browser clients fall back to the default port when it is missing, which leaves the pet
        window silently offline on any non-default port.
        """
        # By the name `/health` may show: a self-built plugin's folder name is not one of them.
        components = self.health.public().items() if self.health is not None else ()
        payload: dict[str, Any] = {
            "version": nox.__version__,
            "commit": buildinfo.short_commit(),
            "level": str(self.state.get("system.level")) if self.state else "starting",
            "components": {k: v.model_dump(mode="json") for k, v in components},
        }
        if self.hub is not None:
            payload["ws_port"] = self.hub.port
        return payload

    def state_json(self, path: str | None = None) -> dict[str, Any]:
        """The authenticated `/api/state` body: the whole snapshot, or one path from it."""
        if self.state is None:
            return {}
        if path:
            return {"path": path, "value": self.state.get(path)}
        return self.state.snapshot()

    async def providers_json(self) -> list[dict[str, Any]]:
        """The `ai.providers` payload; see `nox.core.boot.ai.ProviderCard`."""
        if self.provider_card is None:
            return []
        return await self.provider_card.read()

    # ---- worker and voice callbacks --------------------------------------------------------------

    async def _on_client_disconnected(self, event: Event) -> None:
        client_id = str(event.payload.get("client_id", ""))
        if self.workers.detach(client_id) is not None and self.health is not None:
            self.spawn_task(self.health.run_once())

    async def _cancel_orchestrator(self) -> None:
        if self.orchestrator is not None:
            await self.orchestrator.cancel(reason="kill")

    async def _stop_voice_output(self) -> None:
        if self.speaker is not None:
            await self.speaker.interrupt(reason="kill_switch")

    async def _publish_kept_choice_unreadable(self) -> None:
        assert self.state is not None and self.security is not None
        await self.state.update(
            "privacy.kept_choice_unreadable",
            self.security.privacy.kept_choice_unreadable,
            reason="privacy",
        )

    async def _announce_unreadable_choice(self) -> None:
        """Speak it too, once the voice worker can. The dashboard shows it from the state."""
        assert self.security is not None
        worker = self.workers.get("voice")
        if worker is None or not self.security.privacy.kept_choice_unreadable:
            return
        try:
            await asyncio.wait_for(worker.registered.wait(), timeout=VOICE_READY_TIMEOUT_S)
        except TimeoutError:
            return
        await announce_unreadable_choice(
            self.security.privacy, self.extensions, self.config.identity.ui_language
        )

    async def _greet_when_voice_ready(self) -> None:
        worker = self.workers.get("voice")
        if worker is None or self.speaker is None or self.orchestrator is None:
            return
        try:
            await asyncio.wait_for(worker.registered.wait(), timeout=VOICE_READY_TIMEOUT_S)
        except TimeoutError:
            log.warning("voice.worker_not_ready", note="no spoken greeting")
            return
        allowed, reason = (
            self.speech_policy.may_speak("greeting")
            if self.speech_policy is not None
            else (False, "no speech policy")
        )
        if not allowed:
            log.info("voice.greeting_suppressed", reason=reason)
            if self.pet is not None:  # the silent path: settle into idle, no speech
                await self.pet.set_functional(PetFunctional.IDLE, reason="ready-silent")
            return
        language = self.orchestrator.config.default_language
        await self.speaker.say(
            TtsRequest(
                utterance_id=f"greeting:{uuid.uuid4().hex[:8]}",
                text=greeting_text(
                    language,
                    self.health.current() if self.health is not None else {},
                    self.config.ai.router.fallback_chain,
                    offer_setup=self._offers_setup(),
                ),
                language=language,
                channel=self.orchestrator.config.channel,
            )
        )

    def _offers_setup(self) -> bool:
        """Nobody has said a name yet, and an answer could be heard."""
        return (
            not self.config.identity.user_display_name
            and self.security is not None
            and self.security.privacy.allows_capture("microphone")
            and not core_on_air(self)
        )

    # ---- kill switch and supervisor --------------------------------------------------------------

    async def _on_kill_phrase(self, event: Event) -> None:
        if self.security is not None:
            self.report_incomplete_stop(
                await self.security.killswitch.engage(
                    "voice", str(event.payload.get("reason", "kill phrase"))
                )
            )

    def report_incomplete_stop(self, report: KillReport) -> None:
        """Say so when a stop did not end everything. For every way to stop but the shell, which
        reads the answer to its own stop and warns itself."""
        if not report.partial_failure and all(state == "ok" for state in report.hooks.values()):
            return
        proactive: Any = self.extensions.get("proactive")
        if proactive is not None:
            self.spawn_task(proactive.safety.stop_incomplete())

    async def _on_kill_event(self, _: Event) -> None:
        if self.state is not None:
            await self.state.update(
                "system.level", SystemLevel.SAFE_MODE.value, reason="kill_switch"
            )

    async def panic_report(self, *, by: str) -> KillReport:
        """`security.panic`: engage the kill switch, force privacy offline and hide the pet."""
        assert self.security is not None
        report = await self.security.killswitch.panic(by=by)
        self.report_incomplete_stop(report)
        return report

    async def _on_supervisor_kill(self, reason: str, by: str) -> None:
        """`sup.kill` in any mode but `restart`: the kill switch, panic, safe mode.

        Returning tells the supervisor the stop has been carried out; raising makes it terminate
        the process tree.
        """
        if self.security is None:  # a kill during the first boot steps: nothing to stop yet
            log.warning("supervisor.kill_before_security", reason=reason, by=by)
            self._request_shutdown(reason or by)
            raise RuntimeError("stop not carried out: still booting")
        report = await self.security.killswitch.engage("supervisor", reason or by)
        failed = sorted(name for name, result in report.hooks.items() if result != "ok")
        if failed or report.partial_failure:
            what = ", ".join(failed) or report.partial_failure
            raise RuntimeError(f"stop incomplete: {what}")

    def _on_supervisor_restart(self, reason: str) -> None:
        """`sup.kill mode=restart`: the watchdog wants a fresh core, not safe mode.

        Shut down cleanly and let the supervisor respawn. Engaging the kill switch here left Nox
        mute in safe mode with nothing restarted.
        """
        log.warning("core.restart_requested", reason=reason or "supervisor")
        self._request_shutdown(reason or "supervisor restart")

    def _request_shutdown(self, reason: str) -> None:
        """`sup.stop`: the entry point waits on this, calls `stop()` and exits cleanly."""
        log.warning("core.shutdown_requested", reason=reason or "supervisor")
        self.shutdown_requested.set()

    def _supervisor_status(self) -> dict[str, Any]:
        """Heartbeat decoration, plus `booting`, which the supervisor's watchdog reads. The first
        heartbeat goes out before the state manager exists."""
        return {
            "level": str(self.state.get("system.level")) if self.state else "starting",
            "booting": self._booting,
        }


if __name__ == "__main__":  # `python -m nox.app`
    from nox.entrypoints import main

    main()
