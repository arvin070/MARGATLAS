"""The validated task graph: every analytical task, the agent capability that runs it, its scientific prerequisites
and its resources. The planner and the executor both enforce it; nothing (not even a requested target list) can make a
task run before its prerequisites exist.

Task names of the 11 processing stages are the backend pipeline's stage names, so the backend keeps its stage record.
"""

from __future__ import annotations

from dataclasses import dataclass, field

GRAPH_VERSION = "1.1.0"  # 1.1: M24 hazard_verification


@dataclass(frozen=True)
class TaskDef:
    task: str
    agent_id: str
    capability: str | None  # None: the whole agent as one task
    depends_on: tuple[str, ...] = ()  # tasks that must succeed
    uses_if_available: tuple[str, ...] = ()  # tasks whose outputs are used when they exist
    any_of: tuple[str, ...] = ()  # at least one of these must succeed (tracking: one detector)
    streams: tuple[str, ...] = ()  # camera / gnss / imu data needed
    calibrations: tuple[str, ...] = ()  # device / mount
    model: str | None = None  # damage / asset
    database: bool = False
    visual: bool = False
    resources: tuple[str, ...] = ()  # exclusive slots: large_model, gpu, database
    gpu_capable: bool = False
    timeout_s: float | None = None
    outputs: tuple[str, ...] = field(default=())
    processing: bool = True  # part of the backend processing job (else: on request)


TASKS: tuple[TaskDef, ...] = (
    TaskDef("ingest", "sensor_fusion", "time_synchronisation", streams=("gnss", "imu"), outputs=("ingest_run",)),
    TaskDef("align", "sensor_fusion", "gnss_alignment", ("ingest",), streams=("gnss",), outputs=("alignment_run",)),
    TaskDef("orient", "sensor_fusion", "mount_orientation", streams=("imu",), calibrations=("mount",),
            outputs=("orientation_run",)),
    TaskDef("motion", "road_condition_analysis", "vibration_analysis", ("align",), streams=("imu",),
            outputs=("motion_run",)),
    TaskDef("width", "road_geometry", "carriageway_width", ("ingest", "align", "orient"), streams=("camera",),
            calibrations=("device", "mount"), visual=True, outputs=("width_run",)),
    TaskDef("damage_detection", "road_damage", "damage_detection", ("ingest",), streams=("camera",), model="damage",
            visual=True, resources=("large_model",), gpu_capable=True, timeout_s=6 * 3600,
            outputs=("damage_detection_run",)),
    TaskDef("asset_detection", "infrastructure_asset", "asset_detection", ("ingest",), streams=("camera",),
            model="asset", visual=True, resources=("large_model",), gpu_capable=True, timeout_s=6 * 3600,
            outputs=("asset_detection_run",)),
    TaskDef("tracking", "computer_vision", "multi_frame_tracking", ("ingest", "align"),
            any_of=("damage_detection", "asset_detection"), streams=("camera",), calibrations=("device", "mount"),
            visual=True, outputs=("tracking_run",)),
    TaskDef("geolocation", "geospatial_intelligence", "object_geolocation", ("ingest", "align", "tracking"),
            ("orient",), streams=("camera",), calibrations=("device", "mount"), visual=True,
            outputs=("positioning_run",)),
    TaskDef("hazards", "road_condition_analysis", "hazard_evidence_fusion", ("align",),
            ("motion", "width", "geolocation"), streams=("gnss",), outputs=("hazards_run",)),
    TaskDef("assessment", "maintenance_planning", "priorities_and_recommendations", ("hazards",),
            outputs=("assessment_run",)),
    TaskDef("hazard_verification", "evidence_verification", "hazard_verification", ("hazards",),
            ("assessment", "tracking", "geolocation", "motion", "width", "damage_detection", "asset_detection"),
            outputs=("verification_run",)),
    TaskDef("evidence_verification", "evidence_verification", None,
            uses_if_available=("ingest", "align", "orient", "motion", "width", "damage_detection", "asset_detection",
                               "tracking", "geolocation", "hazards", "assessment", "hazard_verification")),
    TaskDef("uncertainty_assessment", "uncertainty_assessment", "uncertainty_summary",
            uses_if_available=("ingest", "align", "orient", "motion", "width", "damage_detection", "asset_detection",
                               "tracking", "geolocation", "hazards", "assessment", "hazard_verification")),
    TaskDef("historical_monitoring", "historical_monitoring", None, database=True,
            resources=("database",), processing=False),
    TaskDef("report_generation", "report_generation", "gis_and_reports", database=True, resources=("database",),
            processing=False),
    TaskDef("government_coworker", "government_coworker", "grounded_answers", database=True,
            resources=("database", "large_model"), processing=False),
)  # fmt: skip

BY_NAME = {t.task: t for t in TASKS}
PIPELINE_STAGES = ("ingest", "align", "orient", "motion", "width", "damage_detection", "asset_detection", "tracking",
                   "geolocation", "hazards", "assessment")  # fmt: skip
PROCESSING_TASKS = tuple(t.task for t in TASKS if t.processing)


def validate_graph(registry) -> None:
    """The graph is consistent with the registered agents: every task's agent and capability exist, dependencies
    exist and come earlier (the tuple order is a topological order), and declared outputs match the capability."""
    seen: set[str] = set()
    for t in TASKS:
        agent = registry.get(t.agent_id)
        cap = agent.capability(t.capability) if t.capability else None
        for d in (*t.depends_on, *t.uses_if_available, *t.any_of):
            if d not in BY_NAME:
                raise ValueError(f"task {t.task}: unknown dependency {d}")
            if d not in seen:
                raise ValueError(f"task {t.task}: dependency {d} is not earlier in the graph")
        outs = set(cap.outputs) if cap and cap.outputs else {o.name for o in agent.spec.outputs}
        if set(t.outputs) - outs:
            raise ValueError(f"task {t.task}: outputs {set(t.outputs) - outs} not produced by {t.agent_id}")
        seen.add(t.task)


def closure(targets: list[str]) -> list[str]:
    """The targets plus every task they need, in graph order (requested subsets keep their prerequisites)."""
    need: set[str] = set()

    def add(n: str) -> None:
        if n in need:
            return
        need.add(n)
        t = BY_NAME[n]
        for d in (*t.depends_on, *t.uses_if_available, *t.any_of):
            add(d)

    for x in targets:
        if x not in BY_NAME:
            raise ValueError(f"unknown task {x!r}")
        add(x)
    return [t.task for t in TASKS if t.task in need]
