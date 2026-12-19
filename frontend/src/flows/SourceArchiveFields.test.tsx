/**
 * A source's archive as its namespace admin sets it: the date's label is "Archived on",
 * the CLI's `--archived-on` in words; a save sends `archived_on` and `preferred_sources`
 * in one card change, and "" for an emptied date; a sibling source is offered as a
 * replacement; a refusal is shown and nothing is reported saved.
 */
import { cleanup, render, screen, waitFor } from "../test/rtl";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/knowledgeSources", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/knowledgeSources")>()),
  updateKnowledgeSource: vi.fn(),
}));
import { updateKnowledgeSource } from "../api/knowledgeSources";
import { ApiError } from "../lib/errors";
import { ARCHIVE_SAVED, SAVE_ARCHIVE, type SourceLifecycle } from "../lib/sourceArchive";
import { axeViolations } from "../test/axe";
import { SourceArchiveFields } from "./SourceArchiveFields";

const STORED: SourceLifecycle = { status: "archived", archived_on: "2026-01-31", preferred: ["docs/new-wiki"] };

function show(lifecycle: SourceLifecycle | null, onSaved = vi.fn()) {
  const user = userEvent.setup();
  const view = render(
    <SourceArchiveFields
      org="o"
      namespace="docs"
      name="old-wiki"
      lifecycle={lifecycle}
      siblings={["old-wiki", "new-wiki", "handbook"]}
      onSaved={onSaved}
    />,
  );
  return { user, onSaved, ...view };
}

const sent = () => vi.mocked(updateKnowledgeSource).mock.calls.at(-1);

describe("SourceArchiveFields", () => {
  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
  });

  // Fails when the label changes from the words the search tooltip and the CLI use, or
  // when the stored archive is not what the fields start from.
  it("shows the stored archive under the label Archived on", async () => {
    const { container } = show(STORED);
    expect(screen.getByLabelText("Archived on")).toHaveValue("2026-01-31");
    expect(screen.getByLabelText("Preferred sources")).toHaveValue("docs/new-wiki");
    expect(await axeViolations(container)).toEqual([]);
  });

  // Fails when the two fields go in separate calls, when a replacement is sent twice, or
  // when the source itself is offered as its own replacement.
  it("sends the date and the replacements in one card change", async () => {
    const answer: SourceLifecycle = { status: "archived", archived_on: "2026-02-28", preferred: ["docs/new-wiki"] };
    vi.mocked(updateKnowledgeSource).mockResolvedValue({ card: { lifecycle: answer } } as never);
    const { user, onSaved } = show(null);
    expect(screen.queryByRole("button", { name: "Add old-wiki" })).toBeNull();
    await user.type(screen.getByLabelText("Archived on"), "2026-02-28");
    await user.click(screen.getByRole("button", { name: "Add new-wiki" }));
    await user.type(screen.getByLabelText("Preferred sources"), ", new-wiki, other/handbook");
    await user.click(screen.getByRole("button", { name: SAVE_ARCHIVE }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(answer));
    expect(sent()).toEqual([
      { org: "o", namespace: "docs" },
      "old-wiki",
      { archived_on: "2026-02-28", preferred_sources: ["new-wiki", "other/handbook"] },
    ]);
    expect(screen.getByRole("status")).toHaveTextContent(ARCHIVE_SAVED);
  });

  // Fails when an emptied date is left out (which keeps it) instead of sent as "".
  it("clears the archive with an empty date and an empty list", async () => {
    vi.mocked(updateKnowledgeSource).mockResolvedValue({ card: { lifecycle: null } } as never);
    const { user, onSaved } = show(STORED);
    await user.clear(screen.getByLabelText("Archived on"));
    await user.clear(screen.getByLabelText("Preferred sources"));
    await user.click(screen.getByRole("button", { name: SAVE_ARCHIVE }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(null));
    expect(sent()?.[2]).toEqual({ archived_on: "", preferred_sources: [] });
  });

  // Fails when a refusal is swallowed or the archive is reported saved anyway.
  it("shows the server's refusal and reports nothing saved", async () => {
    vi.mocked(updateKnowledgeSource).mockRejectedValue(
      new ApiError({
        status: 422,
        code: "VALIDATION_FAILED",
        message: "preferred_sources entry 'new-wikki' names no source in 'docs'.",
      }),
    );
    const { user, onSaved } = show(STORED);
    await user.click(screen.getByRole("button", { name: SAVE_ARCHIVE }));
    expect(await screen.findByRole("alert")).toHaveTextContent("new-wikki");
    expect(onSaved).not.toHaveBeenCalled();
    expect(screen.queryByRole("status")).toBeNull();
  });
});
