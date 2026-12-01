"""Article type: asked from the USER before planning (default: research article).

It determines the suggested section skeleton (in the manuscript language), typical length and reference count,
the verified notes needed per section (coverage threshold; results and methods sections are exempt), the
planner/writer/reviewer focus and where findings come from (literature or the user's own data).

Lengths and reference counts are TYPICAL ranges; the target journal's rules always take precedence.
"""

from __future__ import annotations

from dataclasses import dataclass

from manuscript.profiles.language import language_code
from manuscript.storage.database import Database

REVIEWER_ROLES = ("reviewer1", "reviewer2", "editor")


@dataclass(frozen=True)
class SectionTemplate:
    id: str
    titles: dict[str, str]   # language code → section heading
    goal: str
    share: float             # share of the total length

    def title(self, language: str) -> str:
        return self.titles.get(language, self.titles["en"])


def _sec(sid: str, en: str, tr: str, goal: str, share: float) -> SectionTemplate:
    return SectionTemplate(sid, {"en": en, "tr": tr}, goal, share)


@dataclass(frozen=True)
class ArticleType:
    key: str
    name: str
    words: tuple[int, int]
    refs: tuple[int, int]
    abstract_words: int
    structured_abstract: bool
    min_notes: int                     # verified notes per section
    needs_data: bool                   # findings come from the user's data
    sections: tuple[SectionTemplate, ...]
    planning: str
    writing: str
    review: str
    results_sections: tuple[str, ...] = ()
    methods_sections: tuple[str, ...] = ()
    discussion_sections: tuple[str, ...] = ()
    introduction_sections: tuple[str, ...] = ("1",)

    def kind_of(self, section_id: str) -> str:
        for kind, ids in (("results", self.results_sections), ("methods", self.methods_sections),
                          ("discussion", self.discussion_sections), ("introduction", self.introduction_sections)):
            if section_id in ids:
                return kind
        return ""

    def outline(self, language: str) -> list[dict]:
        """Suggested skeleton; target words = middle of the typical length × section share."""
        mid = sum(self.words) // 2
        return [{"id": s.id, "title": s.title(language), "goal": s.goal, "target_words": round(mid * s.share, -1),
                 "kind": self.kind_of(s.id)} for s in self.sections]

    def prompt_rule(self, role: str) -> str:
        """Type-specific rules appended to a role's instructions."""
        head = f" ARTICLE TYPE: {self.name}."
        if role == "planner":
            res = (" Mark results sections in set_outline with \"kind\": \"results\": numbers in these sections come "
                   "ONLY from the user's data." if self.needs_data else "")
            res += (" Mark the methods section with \"kind\": \"methods\". Results and methods sections are exempt "
                    "from the per-section note threshold; do not mark sections that synthesize literature (e.g. "
                    "Results in a systematic review). Mark the discussion/conclusion/future-work sections \"kind\": "
                    "\"discussion\" and the introduction \"kind\": \"introduction\": they are written after the "
                    "sections they interpret.")
            return (f"{head} Typical length {self.words[0]}-{self.words[1]} words, {self.refs[0]}-{self.refs[1]} "
                    f"references (the target journal's rule takes precedence). Suggested skeleton: "
                    f"get_outline_template. {self.planning}{res}")
        if role == "writer":
            res = (" RESULTS SECTION ([results] in get_outline): findings are read ONLY from the fixed results folder "
                   "(files starting with results/ in list_datasets); every number carries a [D:results/...] tag in "
                   "its sentence; no other data file or literature note [N-xxxx] can be the source of a results "
                   "number (that would present someone else's finding as yours). Use the tables/figures coming "
                   "from the folder; if a new results table is needed, its data_file must be inside results/."
                   if self.needs_data else "")
            return f"{head} {self.writing}{res}"
        if role in REVIEWER_ROLES:
            return f"{head} Evaluation criteria specific to this type: {self.review}"
        if role == "researcher":
            return (f"{head} Target per section: at least {self.min_notes} verified notes (results and methods "
                    f"sections excluded); {self.refs[0]}-{self.refs[1]} references in total.")
        return head


ARTICLE_TYPES: dict[str, ArticleType] = {t.key: t for t in (
    ArticleType(
        "research", "Research article", (4000, 8000), (30, 60), 250, False, 4, True,
        (_sec("1", "Introduction", "Giriş", "Problem, gap, aim and contribution", 0.15),
         _sec("2", "Related Work", "İlgili Çalışmalar", "Literature and research gap", 0.15),
         _sec("3", "Method", "Yöntem", "Sample, data collection, analysis", 0.20),
         _sec("4", "Results", "Bulgular", "Findings from the user's data (without interpretation)", 0.20),
         _sec("5", "Discussion", "Tartışma", "Comparison of the findings with the literature, limitations", 0.20),
         _sec("6", "Conclusion", "Sonuç", "Contribution, recommendations", 0.10)),
        planning="IMRaD structure. The Results section rests entirely on the user's data; literature concentrates "
                 "in Introduction, Related Work and Discussion. If the results folder (results/) is empty, ask the "
                 "user to put the analysis code and its outputs there.",
        writing="Findings come ONLY from the fixed results folder: put a [D:results/file.csv] tag on the sentence "
                "with the number or move it into a table (add_table, data_file); do not produce findings from the "
                "literature. In the Discussion compare your own findings with the literature [N-xxxx]. Write the "
                "Method section in the past tense, in reproducible detail.",
        review="Validity and reproducibility of the method, whether the findings follow from the data, "
               "claim-evidence fit, relation of the discussion to the literature, honesty about limitations.",
        results_sections=("4",), methods_sections=("3",), discussion_sections=("5", "6")),
    ArticleType(
        "review", "Review / Survey article", (8000, 15000), (80, 200), 300, False, 8, False,
        (_sec("1", "Introduction", "Giriş", "Importance of the field, scope and contribution of the review", 0.10),
         _sec("2", "Review Methodology", "Derleme Yöntemi", "Scope, search strategy, selection criteria", 0.08),
         _sec("3", "Background and Key Concepts", "Kavramsal Çerçeve", "Core concepts and definitions", 0.12),
         _sec("4", "Thematic Review", "Tematik İnceleme", "Classification (taxonomy) and synthesis of themes", 0.40),
         _sec("5", "Comparison and Open Problems", "Karşılaştırma ve Açık Sorunlar", "Comparison of approaches",
              0.15),
         _sec("6", "Future Directions", "Gelecek Araştırma Yönleri", "Research agenda", 0.10),
         _sec("7", "Conclusion", "Sonuç", "Main takeaways", 0.05)),
        planning="Split the Thematic Review into subsections by a classification (taxonomy) (4.1, 4.2 ...). Source "
                 "demand is high: coverage threshold of 8 notes per section. Summarize the search process in the "
                 "Review Methodology.",
        writing="Do not summarize studies one by one; SYNTHESIZE them under themes by comparison (similarity, "
                "contradiction, gap). Use comparison tables (add_table, note_ids). Every claim should rest on "
                "several sources.",
        review="Breadth and recency of the coverage, consistency of the classification, whether the synthesis goes "
               "beyond summary, important missing studies, originality of the open problems and future directions.",
        methods_sections=("2",), discussion_sections=("5", "6", "7")),
    ArticleType(
        "systematic", "Systematic review (PRISMA)", (6000, 10000), (40, 150), 300, True, 6, False,
        (_sec("1", "Introduction", "Giriş", "Rationale and research questions", 0.12),
         _sec("2", "Methods", "Yöntem", "Eligibility criteria, sources, search, selection, data extraction, risk of "
                                        "bias", 0.25),
         _sec("3", "Results", "Bulgular", "Selection flow, study characteristics, synthesis", 0.33),
         _sec("4", "Discussion", "Tartışma", "Interpretation of the evidence", 0.18),
         _sec("5", "Limitations", "Sınırlılıklar", "Limitations of the review process", 0.05),
         _sec("6", "Conclusion", "Sonuç", "Implications for practice and research", 0.07)),
        planning="PRISMA 2020 structure. The screening log (manuscript prisma) is the basis of Methods and Results: "
                 "all searches must go through the system. State the research questions explicitly in the "
                 "Introduction.",
        writing="Take the search counts (found, excluded, included) from the screening log and put a [D:screening] "
                "tag on the sentence. Give the characteristics of the included studies in a table. In the synthesis "
                "link every finding to its source [N-xxxx].",
        review="PRISMA compliance, reproducibility of the search strategy, clarity of the eligibility criteria, "
               "consistency of the selection flow, risk-of-bias assessment, fit of the synthesis with the evidence.",
        methods_sections=("2",), discussion_sections=("4", "5", "6")),
    ArticleType(
        "meta", "Meta-analysis", (5000, 9000), (40, 120), 300, True, 6, True,
        (_sec("1", "Introduction", "Giriş", "Rationale and hypotheses", 0.12),
         _sec("2", "Methods", "Yöntem", "Search, selection, effect-size computation, statistical model", 0.25),
         _sec("3", "Results", "Bulgular", "Selection flow, pooled effect, heterogeneity, publication bias", 0.33),
         _sec("4", "Discussion", "Tartışma", "Interpretation of the findings and limitations", 0.22),
         _sec("5", "Conclusion", "Sonuç", "Implications", 0.08)),
        planning="PRISMA + statistical analysis. Effect sizes come from the user's results folder (results/); "
                 "search counts from the screening log.",
        writing="Take values such as effect size, confidence interval and heterogeneity (I²) ONLY from the data file "
                "and tag them [D:file]; use [D:screening] for search counts. The user adds the forest plot as a "
                "figure.",
        review="Inclusion criteria, correctness of the effect-size computation, model choice (fixed/random), "
               "heterogeneity and publication-bias analysis, sensitivity analysis.",
        results_sections=("3",), methods_sections=("2",), discussion_sections=("4", "5")),
    ArticleType(
        "short", "Short communication / Letter", (1500, 3000), (10, 20), 150, False, 3, True,
        (_sec("1", "Introduction", "Giriş", "Problem and aim (brief)", 0.25),
         _sec("2", "Methods", "Yöntem", "Concise method", 0.20),
         _sec("3", "Results", "Bulgular", "Main finding", 0.25),
         _sec("4", "Discussion", "Tartışma", "Significance and limitation", 0.30)),
        planning="Build around a single, clear finding; few sections and references.",
        writing="Write short and dense; one main message. Findings from the user's data ([D:file]).",
        review="Significance of the finding and its merit for rapid publication, adequacy of the method, scope of "
               "the claim.",
        results_sections=("3",), methods_sections=("2",), discussion_sections=("4",)),
    ArticleType(
        "case", "Case study", (2000, 5000), (15, 40), 200, False, 3, True,
        (_sec("1", "Introduction", "Giriş", "Significance of the case", 0.15),
         _sec("2", "Case Description", "Vaka Sunumu", "Context and events (the user's data)", 0.35),
         _sec("3", "Analysis and Discussion", "Analiz ve Tartışma", "Relating to the literature", 0.35),
         _sec("4", "Conclusion and Lessons", "Sonuç ve Çıkarımlar", "Generalizable lessons", 0.15)),
        planning="Case information comes entirely from the user; literature goes into the Analysis section.",
        writing="Write case details ONLY from what the user provided ([D:file]); do not invent details. In the "
                "analysis relate the case to the literature [N-xxxx]; do not over-generalize.",
        review="Originality and instructiveness of the case, adequacy of the description, link to the literature, "
               "limits of generalization.",
        results_sections=("2",), discussion_sections=("3", "4")),
    ArticleType(
        "conceptual", "Theoretical / Conceptual paper", (6000, 10000), (50, 120), 250, False, 6, False,
        (_sec("1", "Introduction", "Giriş", "Theoretical gap and contribution", 0.12),
         _sec("2", "Theoretical Background", "Kuramsal Arka Plan", "Existing theories", 0.28),
         _sec("3", "Conceptual Model and Propositions", "Kavramsal Model ve Önermeler", "Model and propositions",
              0.30),
         _sec("4", "Discussion and Implications", "Tartışma ve Çıkarımlar",
              "Theoretical and practical implications",
              0.22),
         _sec("5", "Conclusion", "Sonuç", "Contribution and future research", 0.08)),
        planning="Derive the propositions (P1, P2 ...) logically from the literature; do not claim empirical "
                 "findings.",
        writing="Ground the rationale of every proposition in sources [N-xxxx]; do not present propositions as "
                "tested findings.",
        review="Originality of the theoretical contribution, logical consistency of the propositions and their "
               "grounding in the literature, testability.",
        discussion_sections=("4", "5")),
    ArticleType(
        "methods", "Methods / Technical paper", (4000, 8000), (25, 60), 250, False, 4, True,
        (_sec("1", "Introduction", "Giriş", "Limitations of existing methods and contribution", 0.15),
         _sec("2", "Related Methods", "İlgili Yöntemler", "Compared approaches", 0.15),
         _sec("3", "Proposed Method", "Önerilen Yöntem", "Details of the method (equations)", 0.30),
         _sec("4", "Evaluation", "Değerlendirme", "Experimental setup and results (the user's data)", 0.25),
         _sec("5", "Discussion", "Tartışma", "Strengths/weaknesses", 0.10),
         _sec("6", "Conclusion", "Sonuç", "Contribution", 0.05)),
        planning="Define the method with equations (add_equation); evaluation results come from the user's data.",
        writing="Write the method in reproducible detail. Comparison results ONLY from the data file ([D:file] or a "
                "table); if you take other methods' performance from the literature, cite it with [N-xxxx].",
        review="Novelty and correctness of the method, fairness of the comparison, adequacy of the evaluation, "
               "reproducibility.",
        results_sections=("4",), methods_sections=("3",), discussion_sections=("5", "6")),
    ArticleType(
        "conference", "Conference paper", (3000, 6000), (15, 35), 200, False, 3, True,
        (_sec("1", "Introduction", "Giriş", "Problem and contribution", 0.18),
         _sec("2", "Related Work", "İlgili Çalışmalar", "Brief literature", 0.15),
         _sec("3", "Method", "Yöntem", "Approach", 0.25),
         _sec("4", "Results", "Bulgular", "Results from the user's data", 0.25),
         _sec("5", "Conclusion", "Sonuç", "Contribution and future work", 0.17)),
        planning="The page limit is tight; state the contribution clearly in the first paragraph.",
        writing="Write concisely; findings from the user's data ([D:file]).",
        review="Clarity of the contribution, method, adequacy of the results, suitability of the presentation for "
               "the conference.",
        results_sections=("4",), methods_sections=("3",), discussion_sections=("5",)),
)}
DEFAULT_ARTICLE_TYPE = "research"


def type_key(db: Database) -> str:
    return db.get_meta("article_type", "") or DEFAULT_ARTICLE_TYPE


def type_chosen(db: Database) -> bool:
    return bool(db.get_meta("article_type", ""))


def current_type(db: Database) -> ArticleType | None:
    """The chosen (or default) article type; None only for an unknown stored key."""
    return ARTICLE_TYPES.get(type_key(db))


def outline_template(db: Database) -> list[dict]:
    """Suggested skeleton in the manuscript language."""
    t = current_type(db)
    if t is None:
        raise ValueError("No article type chosen (manuscript type).")
    return t.outline(language_code(db))


def rules_for(role: str, db: Database) -> str:
    t = current_type(db)
    return t.prompt_rule(role) if t else ""


# ───────────── Abstract ─────────────

# Language resources: structured-abstract headings and transition phrases, keyed by manuscript language.
STRUCTURED_HEADINGS = {"en": ["Background", "Methods", "Results", "Conclusions"],
                       "tr": ["Amaç", "Yöntem", "Bulgular", "Sonuç"]}
CONNECTORS = {
    "tr": "Bu amaçla, Bu doğrultuda, Bulgular ... göstermiştir, Buna karşın, Ayrıca, Sonuç olarak, "
          "Bu bulgular ... işaret etmektedir",
    "en": "To this end, Accordingly, The results show, However, In addition, Consequently, These findings suggest",
}

ABSTRACT_GUIDE = (
    "STRUCTURE: (1) OPENING, 1-2 sentences: importance of the field and the research gap (end on the gap, not on "
    "general knowledge). (2) BODY: aim → method (sample/data/analysis, one sentence) → main findings (with the "
    "body's numbers, most important first). (3) CLOSING, 1-2 sentences: implication and contribution; the claim "
    "must be as strong as in the body (if the body says 'indicates', the abstract does not say 'proves'). "
    "TRANSITIONS: each sentence links logically to the previous one; consecutive sentences do not start with the "
    "same word; no repetition; no abbreviations or citations. METHOD: write a draft first, then review it once for "
    "transitions, repetition, numbers and the word limit, then save it with write_abstract."
)


def abstract_rules(db: Database) -> dict:
    t = current_type(db)
    default_words, structured = (t.abstract_words, t.structured_abstract) if t else (250, False)
    lang = language_code(db)
    user = db.get_meta("abstract_words", "")
    kw = db.get_meta("keywords_range", "")
    kmin, kmax = (int(x) for x in kw.split("-")) if kw else (3, 5)  # same default the CLI suggests
    return {"max_words": int(user) if user else default_words, "max_words_set_by_user": bool(user),
            "keywords_min": kmin, "keywords_max": kmax, "keywords_set_by_user": bool(kw),
            "type_default_words": default_words, "structured": structured,
            "headings": STRUCTURED_HEADINGS.get(lang, STRUCTURED_HEADINGS["en"]) if structured else [],
            "min_sentences": 4, "max_sentence_words": 40, "keywords": f"{kmin}-{kmax}" if kmin != kmax else str(kmin),
            "guide": ABSTRACT_GUIDE, "connectors": CONNECTORS.get(lang, CONNECTORS["en"])}
