"""Response to the journal's reviewers (responder role): comments from the decision letter, targeted revisions."""

from __future__ import annotations

from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.publishing.response import ReviewerResponse


class ResponseTools(ToolGroup):
    @property
    def _response(self) -> ReviewerResponse:
        return ReviewerResponse(self.db)

    def get_decision_letter(self) -> str:
        """Full text of the journal's decision letter (the user loads it with 'manuscript response start')."""
        return self._response.decision_letter()

    def add_reviewer_comment(self, reviewer: str, text: str) -> str:
        """Add one reviewer comment from the letter. reviewer: 'Editor' or 'Reviewer N'. text: the relevant
        sentence(s) of the letter VERBATIM (without the item number); rejected if not found in the letter. Each
        request must be a separate comment."""
        return self._response.add_comment(reviewer, text)

    def list_reviewer_comments(self, status: str | None = None) -> str:
        """This round's reviewer comments, their status (open/answered), responses and linked changes."""
        return self._response.list_comments(status)

    def revise_for_comment(self, comment_id: str, target: str, patches: list[dict],
                           expected_version: int | None = None) -> str:
        """Change ONLY the requested place in the paper for one reviewer comment. target: section id or 'abstract'.
        patches=[{"old":"...","new":"..."}]: 'old' must occur exactly once, at most 700 characters, unchanged context
        at most 120 characters. One comment's total change in a section cannot exceed 35% of the section.
        Do NOT change places the reviewer did not ask about (style, other paragraphs)."""
        return self._response.revise_for_comment(comment_id, target, patches, expected_version)

    def respond_to_comment(self, comment_id: str, response: str, action: str) -> str:
        """Write the response to a comment. action: revised (the text changed) | clarified (explained without a
        change) | declined (respectfully not applied, with a reason). The response must be polite, careful and
        concrete; harsh/defensive or assertive wording, [N-xxxx] tags and claims of changes not made are rejected."""
        return self._response.respond(comment_id, response, action)
