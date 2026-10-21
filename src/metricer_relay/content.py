"""Draft-only content contracts. No image, publishing or account permissions."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

STORY_HASHTAGS = "#JamePreneur #AI #Agents #Agentic #SI #Saas"
NOTICE = "DRAFT for Jame review. Not approved for publishing."
Text = Annotated[str, StringConstraints(min_length=1, max_length=2000, strip_whitespace=True)]
Line = Annotated[str, StringConstraints(min_length=1, max_length=400, strip_whitespace=True)]
ROLE_CONTRACTS = {"jp": "jp_copy_v1", "garyvee": "gary_design_brief_v1", "jame-preneur": "jame_story_v1"}
# The one task each role's skill excerpts may serve. Staging accepts only task-specific skill
# excerpts for that task (never a full skill library), and never a calendar skill for design briefs.
GUSTEN_CONTRACT = "gusten_funnel_build_v1"
# Build roles run on the Claude worker only and return preview files next to their JSON draft.
BUILD_ROLE_CONTRACTS = {"gusten": GUSTEN_CONTRACT}
ROLE_SKILL_TASKS = {"jp": "social-copy", "garyvee": "design-brief", "jame-preneur": "personal-story", "gusten": "funnel-build"}
EXCLUDED_SKILL_WORDS = {"garyvee": ("calendar",)}
ROLE_NAMES = {"jp": "JP (copywriter)", "garyvee": "GaryVee (creative brief specialist)", "jame-preneur": "Jame Preneur (personal storywriter)",
              "gusten": "Gusten (funnel implementation and QA engineer)"}
ROLE_PURPOSES = {
    "jp": "Draft numbered copy options, two distinct three-line captions and separate hashtag sets. Do not pick a winner or generate an image.",
    "garyvee": "Prepare a design brief from the selected copy and visual idea. Preserve that copy verbatim. Return no images or invented asset URLs; report missing original assets.",
    "jame-preneur": "Draft a truthful personal story and platform captions using only supplied incidents. Do not manufacture autobiography, emotions, dialogue or expertise.",
    "gusten": "Build a local design preview of the selected funnel structure and copy under out/build/ (Relay renders the desktop and mobile screenshots after you finish), "
              "map every block to a native GHL element and report QA. Never publish; the final page is assembled with native GHL elements by a separate human step.",
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BaseDraft(Strict):
    status: Literal["draft", "blocked"]
    objective: Text
    approved_source_references: Annotated[list[Line], Field(min_length=1, max_length=40)]
    missing_inputs: Annotated[list[Text], Field(max_length=20)]
    review_notice: Literal[NOTICE]

    @model_validator(mode="after")
    def missing_when_blocked(self):
        if self.status == "blocked" and not self.missing_inputs:
            raise ValueError("blocked drafts must explain missing inputs")
        return self


class Option(Strict):
    id: Annotated[str, StringConstraints(pattern=r"^[HSCV][1-9][0-9]?$", max_length=3)]
    text: Line


class HookOption(Option):
    angle_name: Line
    variant_type: Literal["control", "adjacent", "new"]
    claim_source: Annotated[str, StringConstraints(max_length=400)]
    risk_note: Line
    number_classification: Literal["verified", "deliverable", "target", "unsupported", "none"]


class FirstTest(Strict):
    hook_id: Annotated[str, StringConstraints(max_length=3)]
    rationale: Annotated[str, StringConstraints(max_length=1000)]


class Caption(Strict):
    id: Literal["P1", "P2"]
    lines: Annotated[list[Line], Field(min_length=3, max_length=3)]

    @model_validator(mode="after")
    def single_lines(self):
        if any("\n" in x or "\r" in x for x in self.lines):
            raise ValueError("each caption entry must be one line")
        return self


class HashtagSet(Strict):
    id: Literal["T1", "T2"]
    tags: Annotated[list[Line], Field(min_length=1, max_length=20)]

    @model_validator(mode="after")
    def valid_tags(self):
        if self.tags[-1] != "#JamePreneur" or any(not x.startswith("#") or any(c.isspace() for c in x) for x in self.tags):
            raise ValueError("hashtags must be separate tokens ending #JamePreneur")
        return self


class CopySlide(Strict):
    heading: Line
    description: Line


class JPCopy(BaseDraft):
    hooks: Annotated[list[HookOption], Field(max_length=5)]
    sublines: Annotated[list[Option], Field(max_length=3)]
    ctas: Annotated[list[Option], Field(max_length=3)]
    visual_ideas: Annotated[list[Option], Field(max_length=3)]
    recommended_first_test: FirstTest
    slide_outline: Annotated[list[CopySlide], Field(max_length=10)]
    captions: Annotated[list[Caption], Field(max_length=2)]
    hashtag_sets: Annotated[list[HashtagSet], Field(max_length=2)]

    @model_validator(mode="after")
    def numbered_options(self):
        if self.status == "blocked":
            if any((self.hooks, self.sublines, self.ctas, self.visual_ideas, self.slide_outline, self.captions, self.hashtag_sets)):
                raise ValueError("blocked copy must contain no draft content")
            if self.recommended_first_test.hook_id:  # the rationale may explain why nothing is recommended
                raise ValueError("blocked copy must contain no test recommendation")
            return self
        if self.recommended_first_test.hook_id not in {x.id for x in self.hooks} or not self.recommended_first_test.rationale.strip():
            raise ValueError("recommend an included hook with a first-test rationale, not a declared winner")
        if not 4 <= len(self.hooks) <= 5 or any(not 2 <= len(getattr(self, n)) <= 3 for n in ("sublines", "ctas", "visual_ideas")):
            raise ValueError("draft requires four to five hooks and two to three S/C/V options")
        if len(self.captions) != 2 or len(self.hashtag_sets) != 2:
            raise ValueError("draft requires two captions and two hashtag sets")
        for name, prefix in (("hooks", "H"), ("sublines", "S"), ("ctas", "C"), ("visual_ideas", "V")):
            vals = getattr(self, name)
            if [v.id for v in vals] != [f"{prefix}{i+1}" for i in range(len(vals))]:
                raise ValueError("numbered option labels must be consecutive and match their group")
        if any(len(v.text.split()) > 10 for v in self.hooks) or any(len(v.text.split()) > 16 for v in self.sublines):
            raise ValueError("hook/subline word limit exceeded")
        if [x.id for x in self.captions] != ["P1", "P2"] or self.captions[0].lines == self.captions[1].lines:
            raise ValueError("provide P1 and P2 as two distinct captions")
        if [x.id for x in self.hashtag_sets] != ["T1", "T2"]:
            raise ValueError("provide separate T1 and T2 hashtag sets")
        return self


Label = Annotated[str, StringConstraints(min_length=1, max_length=40, strip_whitespace=True)]
LAYOUTS = ("p3-header", "p3-labelled-steps", "p3-illustrated")


def _all_required(schema: dict):
    # Strict structured output needs every property listed; defaults only serve stored older briefs.
    schema["required"] = list(schema["properties"])
    for prop in schema["properties"].values():
        prop.pop("default", None)


class DesignDiagram(Strict):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_all_required)
    label: Label = Field(description="Exact workflow pill text rendered above the steps.")
    steps: Annotated[list[Label], Field(min_length=3, max_length=3,
                                        description="Exact ordered step labels, one per card, rendered verbatim.")]


class VisualItem(Strict):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_all_required)
    label: Annotated[str, StringConstraints(max_length=80)] = Field(description="Exact selected on-image label, or empty string for unlabeled artwork; compositor draws selected words in Sinar. No invented claims.")
    caption: Annotated[str, StringConstraints(max_length=120)] = Field(description="Exact selected card caption, or empty string. Never add claims to fill space.")
    art_direction: Annotated[str, StringConstraints(min_length=1, max_length=1200)] = Field(description="Text-free conceptual illustration for this item. Describe objects/actions; no lettering, logos, metrics or unapproved proof.")


    @model_validator(mode="after")
    def selected_words(self):
        if (self.label and not self.label.strip()) or not self.art_direction.strip() or (self.caption and not self.caption.strip()):
            raise ValueError("visual labels and art directions must contain words; absent captions must be empty")
        return self


class DesignVisual(Strict):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_all_required)
    arrangement: Literal["single", "comparison", "flow", "grid"] = Field(description="Single illustration, two comparison cards, 3-4 process cards, or four illustrated cards in a 2x2 grid.")
    items: Annotated[list[VisualItem], Field(min_length=1, max_length=4)]

    @model_validator(mode="after")
    def item_count(self):
        if len(self.items) not in {"single":(1,), "comparison":(2,), "flow":(3,4), "grid":(4,)}[self.arrangement]:
            raise ValueError("visual arrangement and item count disagree")
        return self


class DesignSlide(Strict):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_all_required)
    heading: Line
    description: Line
    cta: str
    visual_direction: Text
    required_asset_ids: Annotated[list[Line], Field(max_length=20)]
    layout: Literal[LAYOUTS] = Field("p3-header", description="p3-header: text plus code-drawn waves only. "
                                     "p3-labelled-steps: three structured step cards. "
                                     "p3-illustrated: use for selected illustration, comparison, process or icon-card ideas; artwork is generated, all text and Met composited.")
    diagram: DesignDiagram | None = Field(None, description="Required for p3-labelled-steps; null for all other layouts.")

    visual: DesignVisual | None = Field(None, description="Required only for p3-illustrated; null for other layouts. Copy selected labels/captions exactly. Use art_direction for creative artwork only.")

    @model_validator(mode="after")
    def layout_fields(self):
        if (self.layout == "p3-labelled-steps") != (self.diagram is not None):
            raise ValueError("p3-labelled-steps requires a diagram; p3-header must have none")
        if (self.layout == "p3-illustrated") != (self.visual is not None):
            raise ValueError("p3-illustrated requires visual; other layouts must have none")
        return self


class GaryDesign(BaseDraft):
    width: Literal[1080]
    height: Literal[1350]
    slides: Annotated[list[DesignSlide], Field(max_length=10)]
    composition_notes: Text
    missing_asset_ids: Annotated[list[Line], Field(max_length=20)]

    @model_validator(mode="after")
    def brief_state(self):
        if self.status == "blocked" and self.slides:
            raise ValueError("blocked design brief must contain no slides")
        if self.status == "draft" and not self.slides:
            raise ValueError("draft design brief requires slides")
        return self


class StoryCaption(Strict):
    platform: Literal["Facebook", "Instagram", "LinkedIn"]
    text: Annotated[str, StringConstraints(min_length=1, max_length=5000, strip_whitespace=True)]

    @model_validator(mode="after")
    def length(self):
        prose = " ".join(line for line in self.text.splitlines() if not line.lstrip().startswith("#"))
        lines = [line.strip() for line in self.text.splitlines() if line.strip()]
        if not lines or lines[-1] != STORY_HASHTAGS:
            raise ValueError("each story caption must end with the exact approved hashtag line")
        if not 140 <= len(prose.split()) <= 220:
            raise ValueError("story captions must contain 140-220 prose words")
        return self


class JameStory(BaseDraft):
    story_id: Annotated[str, StringConstraints(pattern=r"^(S-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{2,})?$", max_length=40)]
    image_lines: Annotated[list[Line], Field(max_length=1)]
    aspect_ratio: Literal["4:5"]
    signature_placement: Literal["bottom-right"]
    signature_quality: Literal["HD"]
    signature_asset_id: Annotated[str, StringConstraints(max_length=400)]
    captions: Annotated[list[StoryCaption], Field(max_length=3)]
    photo_asset_id: str  # empty if not supplied, never an invented URL or path
    facts_used: Annotated[list[Text], Field(max_length=30)]

    @model_validator(mode="after")
    def platforms(self):
        if self.status == "blocked":
            if self.image_lines or self.captions or self.facts_used or self.photo_asset_id or self.signature_asset_id:
                raise ValueError("blocked story must contain no invented content or photo")
            return self
        if not self.story_id or not self.image_lines or len(self.captions) != 3:
            raise ValueError("draft requires a story ID, image lines and three captions")
        if {x.platform for x in self.captions} != {"Facebook", "Instagram", "LinkedIn"}:
            raise ValueError("return one caption per platform")
        return self


Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
BUILD_SUFFIXES = (".html", ".css", ".js", ".svg", ".json", ".txt", ".png", ".jpg", ".jpeg", ".webp")
IMAGE_SUFFIXES = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp"}
MAX_BUILD_FILE_BYTES = 5_000_000
VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}
PREVIEW_INDEX = "out/build/index.html"
GHL_ELEMENTS = ("Headline", "Sub-Headline", "Paragraph", "Bullet List", "Button", "Form", "Image", "Video",
                "Divider", "Calendar", "Survey", "Countdown Timer", "FAQ")


def _job_path(path: str, prefix: str, suffixes: tuple[str, ...]) -> str:
    # Plain relative paths inside one job folder: no "..", ".", empty or hidden parts, no backslashes.
    parts = path.split("/")
    if (not path.startswith(prefix) or len(path) > 220 or "\\" in path or "\x00" in path
            or any(p in ("", ".", "..") or p.startswith(".") for p in parts)
            or not all((c.isascii() and c.isalnum()) or c in "._-" for p in parts for c in p) or not path.lower().endswith(suffixes)):
        raise ValueError("build paths must be plain relative files under out/build/ or out/preview/")
    return path


class WorkerBuildFile(Strict):
    """What the worker lists per file: path and purpose only. Hash or size fields are rejected (extra
    fields are forbidden); Relay measures every file itself after the worker has exited."""
    path: str = Field(description="Relative path under out/build/ inside the job workspace.")
    purpose: Line

    @model_validator(mode="after")
    def inside_build(self):
        _job_path(self.path, "out/build/", BUILD_SUFFIXES)
        return self


class BuildFile(WorkerBuildFile):
    """The stored entry: the worker's path and purpose plus the sha256 and bytes Relay measured."""
    sha256: Sha256
    bytes: Annotated[int, Field(ge=1, le=MAX_BUILD_FILE_BYTES)]


class Screenshot(Strict):
    viewport: Literal["desktop", "mobile"]
    width: int = Field(description="1440 for desktop, 390 for mobile.")
    height: int = Field(description="900 for desktop, 844 for mobile.")
    path: str = Field(description="Relative path out/preview/<name>.png inside the job workspace.")
    sha256: Sha256

    @model_validator(mode="after")
    def viewport_size(self):
        _job_path(self.path, "out/preview/", (".png",))
        if (self.width, self.height) != VIEWPORTS[self.viewport]:
            raise ValueError("screenshot size must be 1440x900 for desktop and 390x844 for mobile")
        return self


class WorkerPreview(Strict):
    """What the worker reports. It has no screenshot field: Relay renders and hashes the screenshots itself."""
    local_preview_path: Literal[PREVIEW_INDEX, ""] = Field(description="out/build/index.html; empty only when blocked. Relay creates no public URL.")
    notes: Annotated[str, StringConstraints(max_length=2000)]


class Preview(WorkerPreview):
    screenshots: Annotated[list[Screenshot], Field(max_length=2)]


class GhlBlock(Strict):
    section: Line
    ghl_native_element: Literal[GHL_ELEMENTS]
    content_ref: Line


class FormCheck(Strict):
    id: Line
    fields: Annotated[list[Line], Field(min_length=1, max_length=30)]
    required_ok: bool
    submit_target_described: bool


class ButtonCheck(Strict):
    """What the worker can see in its local preview. Whether GHL renders a native, editable button is
    not knowable from here: that is ghl_acceptance, set only by a separate browser validation."""
    label: Line
    colour_hex: Annotated[str, StringConstraints(pattern=r"^#[0-9A-Fa-f]{6}$")]
    destination: Line
    planned_ghl_element: Literal[GHL_ELEMENTS] = Field(description="The native GHL element this will be built with; buttons and CTAs must be Button.")


class ViewportCheck(Strict):
    result: Literal["pass", "fail", "not_run"]
    issues: Annotated[list[Line], Field(max_length=20)]


class ViewportChecks(Strict):
    desktop: ViewportCheck
    mobile: ViewportCheck


class LocalPreviewQA(Strict):
    forms: Annotated[list[FormCheck], Field(max_length=10)]
    buttons: Annotated[list[ButtonCheck], Field(max_length=30)]
    ctas: Annotated[list[ButtonCheck], Field(max_length=30)]
    viewport_checks: ViewportChecks
    overall: Literal["pass", "fail", "blocked", "not_run"]


GHL_UNVERIFIED = "unverified"


class GustenWorkerBuild(BaseDraft):
    """The worker's answer (the schema it is given). The stored draft is GustenBuild: this plus the
    sha256 and bytes of every build file and the screenshots from relay-build-preview, all measured by Relay
    after the worker has exited."""
    build_files: Annotated[list[WorkerBuildFile], Field(max_length=40)]
    preview: WorkerPreview
    ghl_assembly: Annotated[list[GhlBlock], Field(max_length=60)]
    local_preview_qa: LocalPreviewQA = Field(description="QA of the local preview only (worker-reported).")
    ghl_acceptance: Literal[GHL_UNVERIFIED] = Field(description="Always 'unverified'. Native editability in GHL is "
                                                     "checked by a separate browser validation, never by this worker.")

    @model_validator(mode="after")
    def build_state(self):
        qa = self.local_preview_qa
        vp = (qa.viewport_checks.desktop, qa.viewport_checks.mobile)
        if self.status == "blocked":
            if self.build_files or self.ghl_assembly or self.preview.local_preview_path or qa.forms or qa.buttons or qa.ctas:
                raise ValueError("blocked build must contain no files, assembly or QA items")
            if qa.overall != "blocked" or any(v.result != "not_run" for v in vp):
                raise ValueError("blocked build must report qa overall blocked and viewports not_run")
            return self
        paths = [f.path for f in self.build_files]
        if len(set(paths)) != len(paths):
            raise ValueError("build file paths must be distinct")
        if self.preview.local_preview_path != PREVIEW_INDEX or PREVIEW_INDEX not in paths:
            raise ValueError("draft build requires out/build/index.html as a listed build file and the local preview")
        if not self.ghl_assembly or not qa.ctas:
            raise ValueError("draft build requires a GHL assembly map and at least one CTA in QA")
        if qa.overall == "blocked":
            raise ValueError("draft build cannot report blocked QA")
        if any(v.result == "not_run" for v in vp) and qa.overall == "pass":
            raise ValueError("unobserved viewport checks cannot make local QA pass")
        failed = (any(b.planned_ghl_element != "Button" for b in qa.buttons + qa.ctas)
                  or any(not f.required_ok for f in qa.forms) or any(v.result == "fail" for v in vp))
        if failed and qa.overall != "fail":
            raise ValueError("local_preview_qa overall must be fail when a button or CTA is not planned as a native GHL Button, "
                             "a form fails or a viewport fails")
        return self


class GustenBuild(GustenWorkerBuild):
    """The stored, validated draft: the worker's answer plus Relay's own file hashes and screenshots."""
    build_files: Annotated[list[BuildFile], Field(max_length=40)]
    preview: Preview

    @model_validator(mode="after")
    def screenshot_state(self):
        shots = self.preview.screenshots
        if self.status == "blocked":
            if shots:
                raise ValueError("blocked build must contain no screenshots")
            return self
        if not shots:  # Live preview builds do not require screenshots.
            return self
        if sorted(s.viewport for s in shots) != ["desktop", "mobile"]:
            raise ValueError("draft build requires one desktop and one mobile screenshot")
        if len({s.path for s in shots}) != 2:
            raise ValueError("build and screenshot paths must be distinct")
        return self


class GhlButtonAcceptance(Strict):
    label: Line
    native_button: bool
    editable_in_ghl: bool


class GhlAcceptanceReport(Strict):
    """Written by the separate browser validation of the assembled GHL page (operator CLI
    `ghl-acceptance record`), never by the build worker. Pinned to one validated draft."""
    job_id: Annotated[str, StringConstraints(pattern=r"^job_[0-9a-f]{20}$")]
    draft_sha256: Sha256
    validator: Literal["browser"]
    ghl_page_url: Annotated[str, StringConstraints(pattern=r"^https://[A-Za-z0-9.-]+(/[A-Za-z0-9._~/?#&=%+-]*)?$", max_length=400)]
    checked_at: Annotated[int, Field(ge=1_700_000_000)]
    buttons: Annotated[list[GhlButtonAcceptance], Field(min_length=1, max_length=60)]
    notes: Annotated[str, StringConstraints(max_length=2000)]


def ghl_acceptance_status(report: GhlAcceptanceReport, draft: GustenBuild) -> str:
    """'verified' only when every button and CTA of the draft was seen on the GHL page as a native, editable
    button; otherwise 'rejected'. Raises ValueError when the report does not cover the draft's buttons."""
    want = {b.label for b in draft.local_preview_qa.buttons + draft.local_preview_qa.ctas}
    seen = {b.label: b for b in report.buttons}
    if not want or want - set(seen):
        raise ValueError("the acceptance report must cover every button and CTA label of the validated draft")
    return "verified" if all(seen[label].native_button and seen[label].editable_in_ghl for label in want) else "rejected"


MODELS = {"jp_copy_v1": JPCopy, "gary_design_brief_v1": GaryDesign, "jame_story_v1": JameStory, GUSTEN_CONTRACT: GustenBuild}
# Where the worker's answer differs from the stored draft (the worker is given this schema).
WORKER_MODELS = {GUSTEN_CONTRACT: GustenWorkerBuild}


class BuildFileError(ValueError):
    """A listed build file is missing, unsafe or differs from the validated build. Messages are safe to show."""


PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"


def _png_size(raw: bytes) -> tuple[int, int] | None:
    """(width, height) of a complete PNG: signature, IHDR first, IEND last. None otherwise."""
    if not raw.startswith(b"\x89PNG\r\n\x1a\n") or raw[12:16] != b"IHDR" or not raw.endswith(PNG_END):
        return None
    return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")


def read_build_file(workspace, path: str) -> bytes:
    """One job-workspace file: confined (no symlinks, no ".."), regular and bounded."""
    from pathlib import Path
    from .registry import ContextRejected, _read_confined
    try:
        return _read_confined(Path(workspace).resolve(), path, MAX_BUILD_FILE_BYTES, "build file")
    except ContextRejected as e:
        raise BuildFileError(f"build file {path}: {e.reason}") from None


RELAY_OUT_FILES = ("events.jsonl", "stderr_tail.txt", "last_message.json", "strategy.json")


PREVIEW_FILES = {f"{v}.png" for v in VIEWPORTS}


def check_out_tree(workspace, preview: bool = True) -> None:
    """After a Gusten run, out/ may hold only Relay's own files plus out/build/ and, once Relay has run
    relay-build-preview (`preview`), out/preview/ with only desktop.png and mobile.png. Before that the
    worker may not have created out/preview/ at all. No symlinks, devices or fifos anywhere."""
    import os
    import stat
    from pathlib import Path
    out = Path(workspace) / "out"
    for entry in os.scandir(out):
        if entry.name in RELAY_OUT_FILES and entry.is_file(follow_symlinks=False):
            continue
        if entry.name == "preview" and not preview:
            raise BuildFileError("the worker wrote out/preview/; only Relay renders the screenshots")
        if entry.name not in ("build", "preview") or not entry.is_dir(follow_symlinks=False):
            raise BuildFileError(f"the worker wrote out/{entry.name}; only out/build/ and out/preview/ are allowed")
        if entry.name == "preview" and set(os.listdir(entry.path)) - PREVIEW_FILES:
            raise BuildFileError("out/preview/ may hold only desktop.png and mobile.png")
        for root, dirs, files in os.walk(entry.path, followlinks=False):
            for name in dirs + files:
                mode = os.lstat(os.path.join(root, name)).st_mode
                if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                    rel = os.path.relpath(os.path.join(root, name), workspace)
                    raise BuildFileError(f"{rel} is not a regular file or folder")


def verify_build_files(workspace, obj: GustenBuild) -> None:
    """Every listed file exists in the job workspace with the listed hash; screenshots are PNGs of their viewport."""
    import hashlib
    for f in obj.build_files:
        raw = read_build_file(workspace, f.path)
        if len(raw) != f.bytes or hashlib.sha256(raw).hexdigest() != f.sha256:
            raise BuildFileError(f"build file {f.path}: size or sha256 differs from the listed values")
    for s in obj.preview.screenshots:
        raw = read_build_file(workspace, s.path)
        if hashlib.sha256(raw).hexdigest() != s.sha256:
            raise BuildFileError(f"screenshot {s.path}: sha256 differs from the listed value")
        if _png_size(raw) != (s.width, s.height):
            raise BuildFileError(f"screenshot {s.path}: not a {s.width}x{s.height} PNG")


def seal_build(workspace, worker: GustenWorkerBuild, *, screenshots: bool = True) -> GustenBuild:
    """The stored draft: the worker's answer plus what Relay measures itself after the worker and the preview
    step have exited. Every listed out/build/ file (the contract confines paths there) is read without
    following symlinks and its sha256 and bytes recorded; then the screenshots Relay rendered into
    out/preview/, each checked as a complete PNG of exactly its viewport size. Blocked builds get none."""
    import hashlib
    data = worker.model_dump()
    for f in data["build_files"]:
        if not f["path"].startswith("out/build/"):  # already enforced by WorkerBuildFile; never hash anything else
            raise BuildFileError("build paths must be plain relative files under out/build/")
        raw = read_build_file(workspace, f["path"])
        f.update(sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))
    shots = []
    if screenshots and worker.status == "draft":
        for viewport, (width, height) in VIEWPORTS.items():
            path = f"out/preview/{viewport}.png"
            raw = read_build_file(workspace, path)
            if _png_size(raw) != (width, height):
                raise BuildFileError(f"screenshot {path}: not a {width}x{height} PNG")
            shots.append({"viewport": viewport, "width": width, "height": height, "path": path,
                          "sha256": hashlib.sha256(raw).hexdigest()})
    data["preview"]["screenshots"] = shots
    try:
        return GustenBuild.model_validate(data)
    except ValidationError as e:
        raise BuildFileError(f"build with Relay's hashes and screenshots is invalid: {_safe_errors(e)}"[:400]) from None


def _models(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _models(sub)


FIELD_NAMES = frozenset(name for m in _models(Strict) for name in m.model_fields)


def _safe_errors(e: ValidationError) -> str:
    """Field paths and rule names only. Unknown keys and pydantic's message text can carry submitted
    values, so paths keep only indexes and declared field names, and rules are pydantic's fixed error
    type or one of this module's constant validator messages."""
    found = []
    for x in e.errors(include_url=False, include_input=False, include_context=False):
        path = ".".join(str(p) if isinstance(p, int) or p in FIELD_NAMES else "<unexpected>" for p in x["loc"])
        rule = x["msg"].removeprefix("Value error, ") if x["type"] == "value_error" else x["type"]
        found.append(f"{path or '<root>'}: {rule}")
    return "; ".join(dict.fromkeys(found))


def schema(contract: str) -> dict:
    """The schema the worker is given (for Gusten: without the file hashes and screenshots Relay adds)."""
    return WORKER_MODELS.get(contract, MODELS[contract]).model_json_schema()


def validate(raw: bytes, selected_ids: list[str], max_bytes: int, contract: str, worker_output: bool = False):
    """`worker_output`: the worker's own answer (WORKER_MODELS); otherwise a stored draft (MODELS)."""
    if not raw.strip() or len(raw) > max_bytes:
        raise ValueError("missing or oversized content output")
    model = WORKER_MODELS.get(contract, MODELS[contract]) if worker_output else MODELS[contract]
    try:
        obj = model.model_validate_json(raw)
    except ValidationError as e:
        raise ValueError(f"output does not match {contract}: {_safe_errors(e)}"[:400]) from None
    if isinstance(obj, JPCopy) and any(h.claim_source and h.claim_source not in selected_ids for h in obj.hooks):
        raise ValueError("hook claim_source must be a selected source ID or empty for no factual claim")
    if set(obj.approved_source_references) - set(selected_ids):
        raise ValueError("content output cites sources not selected for this task")
    # This is an output punctuation check, not a prohibition on source-file punctuation.
    if "\u2014" in obj.model_dump_json():
        raise ValueError("content output contains an em dash")
    return obj
