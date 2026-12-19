// A source's archive, as the Library search's badge, the source details and the source's
// Archive section say it. The date's label is the CLI's `--archived-on` in words.

/** A document's lifecycle on a search hit (`use_guidance.lifecycle`): `archived_on` and
 *  `preferred` are absent unless it is archived, and a server older than the fields sends
 *  neither. */
export interface HitLifecycle {
  status: string;
  archived_on?: string | null;
  preferred?: string[] | null;
}

/** A source card's archive (`card.lifecycle`); null when the source is not archived.
 *  `preferred` holds only the replacements the caller can read, as `namespace/name`. */
export interface SourceLifecycle {
  status: "current" | "archived";
  archived_on: string | null;
  preferred: string[];
}

export const ARCHIVED = "Archived";
export const ARCHIVED_ON_LABEL = "Archived on";
export const ARCHIVED_ON_HINT =
  "Searches label its passages archived, with this date; its sync goes on. Empty the date to clear it.";
export const PREFERRED_LABEL = "Preferred sources";
export const PREFERRED_HINT =
  "Comma-separated. A name is a source of this place; namespace/name names one elsewhere and is not checked. " +
  "Readers see only those they can read.";
export const SAVE_ARCHIVE = "Save archive";
export const ARCHIVE_SAVED = "Archive saved.";

/** "<date>. Use <preferred>.": the details' row, without the second sentence when no
 *  replacement is shown. */
export function archivedText(lifecycle: Pick<HitLifecycle, "archived_on" | "preferred">): string {
  const use = lifecycle.preferred?.length ? ` Use ${lifecycle.preferred.join(", ")}.` : "";
  return `${lifecycle.archived_on ?? ""}.${use}`;
}

/** "Archived on <date>. Use <preferred>.": the search badge's tooltip. */
export function archivedLine(lifecycle: Pick<HitLifecycle, "archived_on" | "preferred">): string {
  return `${ARCHIVED_ON_LABEL} ${archivedText(lifecycle)}`;
}

/** The entries of the preferred sources field, as typed: trimmed, once each, none empty. */
export function preferredEntries(typed: string): string[] {
  return [...new Set(typed.split(",").map((entry) => entry.trim()))].filter(Boolean);
}
