"""Per-job prompts, one builder per job kind. Kept short: the rules live in the server instructions of each role."""

from __future__ import annotations

from typing import Callable

from manuscript.experiment.workspace import RUN_OUTPUT_DIR, RUNS_DIR

PromptBuilder = Callable[..., str]


class PromptRegistry:
    """Job kind -> prompt builder. A new job kind registers its builder here; no dispatcher changes."""

    def __init__(self) -> None:
        self._builders: dict[str, PromptBuilder] = {}

    def register(self, kind: str) -> Callable[[PromptBuilder], PromptBuilder]:
        def deco(fn: PromptBuilder) -> PromptBuilder:
            self._builders[kind] = fn
            return fn
        return deco

    def build(self, kind: str, *args, **kwargs) -> str:
        return self._builders[kind](*args, **kwargs)

    def __contains__(self, kind: str) -> bool:
        return kind in self._builders


PROMPTS = PromptRegistry()


def _requests(lead: str, extra: list[str]) -> str:
    return f" {lead}: " + " | ".join(extra) + "." if extra else ""


@PROMPTS.register("plan")
def plan() -> str:
    return ("Planning (automatic pipeline): do NOT ask the user questions; when unsure make a reasonable assumption "
            "and state your assumptions in the submit_result summary. Order: get_brief, get_citation_style, "
            "get_outline_template. Check the originality of the contribution with find_related_work; if needed "
            "sharpen the brief with set_brief (do not change the topic). Build the outline with set_outline based on "
            "the template: give every section a clear goal and target word count; keep the template's \"kind\" "
            "marks (results, methods, discussion, introduction) and mark the sections you add the same way. Write "
            "the key terms with "
            "set_glossary_term and, if the style guide is empty, a short guide with set_style_guide. For sections "
            "that need literature: create_task('researcher', 'research', <search topic or DOI list>). For a study "
            "that needs data: get_app_status; if app/TASK.md is empty, send the experiment plan with "
            "request_experiment (goal, public datasets with their official sources, experiments, baselines, "
            "metrics, number of seeds, requested tables and figures).")


@PROMPTS.register("research")
def research(section_id: str, title: str, goal: str, have: int, need: int) -> str:
    return (f"Section {section_id} ('{title}'; goal: {goal or '-'}) lacks sources: {have}/{need} verified notes. "
            f"First look at existing notes with search_notes and link suitable ones to section '{section_id}' with "
            "tag_note. Then search with find_related_work (citation_chain if needed) and decide on every result "
            "(add_source_doi, or screen 'excluded' + reason); from the added sources extract at least "
            f"{need - have} verified notes with add_note(..., sections=['{section_id}']). "
            "If you cannot reach the target, write why in submit_result.")


@PROMPTS.register("research_request")
def research_request(payload: str) -> str:
    return (f"Source request from another role: {payload or '(no details)'}. Meet it with find_related_work / "
            "citation_chain / add_source_doi; decide on every result (add_source_doi, or screen 'excluded' + "
            "reason), extract verified notes from the added sources with add_note and link them to the relevant "
            "section (sections=[...]). Write what you could not meet in submit_result.")


@PROMPTS.register("write_section")
def write_section(section_id: str) -> str:
    return (f"Write the text of section {section_id}. Order: get_write_context('{section_id}') (brief, style, "
            "glossary, cards, section, notes and objects in one call; do not read them separately), search_notes if "
            f"needed, write_section, run_checks('{section_id}') and check_xrefs; fix this section's errors and style "
            "warnings (long_sentence, assertive_phrase, ai_pattern, repetition, abbreviation_redefined, "
            "reporting_verb) with apply_patch.")


@PROMPTS.register("card")
def card(section_id: str) -> str:
    return f"Read get_section('{section_id}') and write its card with set_card."


@PROMPTS.register("verify")
def verify(section_id: str) -> str:
    return (f"Verify section {section_id}: get_verify_context('{section_id}') (section, run_checks result and the "
            "cited notes in one call); record problems with log_issue; "
            f"if there are none, set_section_status('{section_id}', 'checked').")


@PROMPTS.register("review")
def review(round_no: int, prev_version: int | None, last_version: int) -> str:
    if round_no == 1 or prev_version is None:
        return "Read the manuscript with get_review_criteria and get_manuscript; send your report with submit_review."
    return (f"Round {round_no}. Do not read the full text. Examine the changes with get_my_review({round_no - 1}), "
            f"get_responses_to_my_issues and get_diff({prev_version}, {last_version}); send your new report with "
            "submit_review.")


@PROMPTS.register("decide")
def decide(round_no: int) -> str:
    return (f"Round {round_no}: read both reports with review_scores and get_reviews, get_section_cards if needed. "
            "Look at open issues with list_issues; reject unnecessary/wrong requests with a reason via dismiss_issue. "
            "Give the decision with submit_decision; state the author's order of priorities in its summary.")


@PROMPTS.register("revise")
def revise(section_id: str) -> str:
    return (f"Revision of section {section_id}: get_revise_context('{section_id}') (open issues, section and cited "
            "notes in one call), search_notes if needed. Make the changes with apply_patch (no full rewrite). "
            "respond_issue for every issue (if you disagree, resolved=false and a reason). Then run_checks.")


@PROMPTS.register("abstract")
def abstract() -> str:
    return ("Write the manuscript's ABSTRACT; the manuscript is final and the abstract must reflect its LAST state. "
            "Order: get_abstract_rules (STRUCTURE guide, word limit and connector examples), get_brief, get_outline, "
            "get_section_cards; read the Introduction, Results/[results] and Conclusion sections IN FULL with "
            "get_section. The opening sentence gives importance and gap, the development gives aim-method-findings "
            "(with the numbers from the body), the closing sentence gives the implication; link the sentences with "
            "effective transitions. Review the draft once, get the version with get_abstract, save with "
            "write_abstract; if it is rejected or returns a WARNING, fix it and save again. Then write the "
            "HIGHLIGHTS: get_highlights_rules (at most 5 items, word limit per item), get the version with "
            "get_highlights; every item is a single main finding or contribution, do not copy sentences from the "
            "abstract; save with write_highlights, if rejected fix it according to the reason.")


@PROMPTS.register("copyedit")
def copyedit(section_id: str) -> str:
    return (f"Copyedit section {section_id}: get_copyedit_context('{section_id}') (style, glossary, lint and section "
            "in one call). Fix the lint findings and language problems with copyedit_patch; "
            "rewrite a rejected patch without touching citations/numbers/quotes.")


@PROMPTS.register("humanize")
def humanize(target: str) -> str:
    what = "the abstract" if target == "abstract" else f"section {target}"
    return (f"Humanize {what}: get_humanize_context('{target}') (style guide, glossary, humanizer scan and the text "
            f"in one call). Mark the tells, rewrite them with copyedit_patch('{target}', ...), run "
            f"humanizer_scan('{target}') again and fix what survived. Meaning, numbers and citations do not change.")


@PROMPTS.register("copyedit_abstract")
def copyedit_abstract() -> str:
    return ("Copyedit the abstract: get_abstract, get_style_guide, get_glossary. In particular strengthen the "
            "opening-development-closing flow and the sentence transitions (connectors, repeated sentence openings, "
            "unnecessary words); fix with copyedit_patch('abstract', ...) (numbers and meaning do not change).")


@PROMPTS.register("respond_parse")
def respond_parse() -> str:
    return ("Split the decision letter into items: get_decision_letter; add every request of the editor and of each "
            "reviewer as a separate item, VERBATIM, with add_reviewer_comment. Do NOT change the manuscript and do "
            "not write responses in this task. At the end check with list_reviewer_comments that no item is missing.")


@PROMPTS.register("respond")
def respond(reviewer: str, open_items: int) -> str:
    return (f"Answer the '{reviewer}' items ({open_items} open items): only the {reviewer} items from "
            "list_reviewer_comments('open'). For each item read the relevant section, change ONLY the requested "
            "place with small patches via revise_for_comment, run run_checks, then write a polite and concrete "
            "answer with respond_to_comment. Do not touch the manuscript as a whole.")


@PROMPTS.register("cover")
def cover() -> str:
    return ("Write the body of the cover letter for the target journal: get_submission, get_abstract, get_brief, "
            "get_section_cards (get_section for Introduction/Conclusion if needed), get the version with "
            "get_cover_letter, save with write_cover_letter.")


# ───────────── Experiment pipeline (AI engineer + code review) ─────────────

@PROMPTS.register("design")
def experiment_design(extra: list[str]) -> str:
    return ("Experiment pipeline, phase DESIGN (before coding): get_app_status and get_experiment_status; read the app "
            "topic (TASK.md) and the literature with get_brief, get_outline, search_notes/get_notes. Fill ONLY "
            "DESIGN.md: the gap in the literature based on [N-xxxx] notes (do not invent studies/numbers not in the "
            "notes), a method suited to this gap and its rationale (why the alternatives were not chosen), current "
            "and strong baselines, data/split and leakage prevention, metric + seeds + statistical test, ablation "
            "and planned tables/figures, smoke/pilot/main configurations. Do NOT write code or run scripts: the next "
            "step is the reviewers' design review. Fix until get_experiment_status shows no design problem."
            + _requests("Experiment requests to include in the design", extra))


@PROMPTS.register("design_review")
def design_review() -> str:
    return ("DESIGN REVIEW before coding (single round). Read the brief, TASK.md, DESIGN.md and the literature notes "
            "the design relies on with get_code_review_package. There is no code or pilot yet: decide whether the "
            "gap is supported by the notes, whether the method suits this gap, whether the baselines are current, "
            "the data split and leakage prevention, the metric/seeds/statistical test, and whether the planned "
            "tables/figures suffice for the manuscript's claim. Send with submit_code_review: verdict "
            "'proceed_to_coding' or 'needs_fixes'; file='DESIGN.md' in the items. Make problems 'major' that would "
            "waste the work unless fixed before coding.")


@PROMPTS.register("build")
def experiment_build(extra: list[str], design_reviewed: bool) -> str:
    if design_reviewed:
        first = ("(1) Read the design review items with get_code_issues; address every item in DESIGN.md (and in the "
                 "planned code if needed) and answer with respond_code_issue 'fixed' (what changed) or 'declined' "
                 "with a reason. While a design item is open the pipeline does not move to code review. ")
    else:  # pipeline started before the design review existed
        first = ("(1) Fill DESIGN.md: the gap in the literature based on [N-xxxx] notes, a method suited to this gap "
                 "and its rationale, baselines, data/split, metric + seeds + statistical test, planned tables and "
                 "figures, smoke/pilot/main configurations. ")
    return ("Experiment pipeline, phase BUILD: get_app_status and get_experiment_status; read the app topic and the "
            "literature with get_brief, get_outline, search_notes/get_notes. " + first +
            "(2) If the data is not in data/: a resumable download script run with mode='prepare' (official public "
            "sources only; a dataset behind a registration or licence form goes to the user, see your rules). "
            "Write the code according to DESIGN.md (requirements.txt + install_requirements). (3) Fix until "
            "run_script(mode='smoke') finishes without errors. (4) run_script(mode='pilot'); check the pilot tables "
            "and PNGs by eye. Do NOT START the main training: the next step is the reviewers' review of the code and "
            "pilot." + _requests("Also experiment requests to include in the design", extra))


@PROMPTS.register("code_review")
def code_review(cycle: int, max_cycles: int, request: bool = False) -> str:
    if request:
        reads = (" the experiment requests of this cycle and the code diff since the main training (review only "
                 "what the requests changed)")
    elif cycle > 1:
        reads = " and the code diff with the answers given to the previous round's items"
    else:
        reads = " (and, if any, whether the design review items were addressed)"
    return (f"CODE REVIEW before the main training, round {cycle}/{max_cycles}. Read the design, the pilot results"
            + reads +
            " with get_code_review_package; examine the needed code files with read_app_file. Decide explicitly "
            "whether the planned tables and figures are sufficient for the manuscript. Send your report with "
            "submit_code_review"
            + ("; this is the LAST round: write only what must be fixed before the main training." if cycle == max_cycles
               else "."))


@PROMPTS.register("fix")
def experiment_fix(cycle: int, extra: list[str]) -> str:
    # Experiment requests opened while the pipeline runs are closed as 'folded into the design' after the main run
    # (ExperimentPipeline), so the engineer also sees them in a fix round.
    return (f"Experiment pipeline, phase FIX (review round {cycle}): read the reviewers' verdicts, the sufficiency "
            "assessment and the items with get_code_issues. Fix every item in the code (and in DESIGN.md if needed); "
            "answer with respond_code_issue 'fixed' (what changed) or 'declined' with a reason. Change ONLY what the "
            "items ask for. If the code changed, run_script(mode='smoke') and then mode='pilot'; check the outputs "
            "by eye. Do not start the main training in this task."
            + _requests("Experiment requests that arrived while the pipeline ran (fold them into the design and "
                        "code if needed)", extra))


@PROMPTS.register("main")
def experiment_main(run_id: str, outputs: list[str]) -> str:
    figs = [f"{RUNS_DIR}/{run_id}/{RUN_OUTPUT_DIR}/{o}" for o in outputs if o.endswith(".png")]
    return (f"Experiment pipeline, phase MAIN: the main training {run_id} was run by the orchestrator and has "
            "finished; its outputs were exported to the results/ folder. Do NOT CHANGE the code and do NOT RUN "
            "scripts. Produced: " + (", ".join(outputs) or "(none)") + ". "
            + ("Check the figures by eye with Read: " + ", ".join(figs) + ". " if figs else "")
            + "Give every table and figure a caption with set_result_caption. Write the problems you see "
              "(overflowing text, empty panel, unexpected number) in the submit_result summary without fixing them.")


@PROMPTS.register("experiment_request")
def experiment_request(payload: str) -> str:
    return (f"Experiment/analysis request: {payload or '(no details)'}. get_app_status; if the request comes from a "
            "reviewer item or an issue, read its full text with list_reviewer_comments / list_issues. Implement ONLY "
            "what is asked (do not change the main experiment's code needlessly) and run it with run_script in the "
            "order smoke → pilot; check the pilot outputs by eye. Do NOT run mode='main': the reviewers check the "
            "change first, then the orchestrator runs the main training. In submit_result write what you changed "
            "and which pilot (RUN-xxxx) shows it; if the request needs no code change (existing results answer it), "
            "change nothing and write where the answer is; if you could not meet it, write why.")


@PROMPTS.register("request_pilot")
def request_pilot() -> str:
    return ("Experiment pipeline, phase REQUEST: the experiment requests are answered (get_experiment_status) but "
            "the changed code has no successful smoke test + pilot. Fix the errors (get_run_log) and run "
            "run_script(mode='smoke'), then mode='pilot'. Do not run mode='main'.")


# ───────────── Notes appended to research prompts ─────────────

def reference_budget_note(used: int, limit: int) -> str:
    """Parallel sessions share the same budget: each sees what is left."""
    if used >= limit:
        return (f" REFERENCE LIMIT REACHED ({used}/{limit}): do NOT ADD new sources (add_source_doi is rejected); only "
                "extract notes from existing sources with search_notes / add_note and link them to the section.")
    return (f" Reference budget: {used}/{limit} recorded, {limit - used} left (shared with the other sections); add "
            "a new source only if you cannot extract notes from the existing sources.")
