import { useId, useState } from "react";
import { Button } from "@clickhouse/click-ui/Button";
import { Label } from "@clickhouse/click-ui/Label";
import { TextField } from "@clickhouse/click-ui/TextField";
import { updateKnowledgeSource } from "../api/knowledgeSources";
import { Alert } from "../components/ui";
import { BusyButton } from "../components/ui/BusyButton";
import { humanizeError } from "../lib/errorWords";
import {
  ARCHIVE_SAVED,
  ARCHIVED_ON_HINT,
  ARCHIVED_ON_LABEL,
  PREFERRED_HINT,
  PREFERRED_LABEL,
  preferredEntries,
  SAVE_ARCHIVE,
  type SourceLifecycle,
} from "../lib/sourceArchive";

/**
 * A source's archive as a namespace admin sets it: the date it is archived from and the
 * sources that replace it, sent together in one card change. An empty date is sent as ""
 * and clears it; an empty list clears the replacements. The other sources of the place are
 * offered as replacements; any `namespace/name` may be typed. The replacements shown are
 * those the admin can read, so one the admin cannot read is dropped by a save.
 */
export function SourceArchiveFields({
  org,
  namespace,
  name,
  lifecycle,
  siblings,
  onSaved,
}: {
  org: string;
  namespace: string;
  name: string;
  /** The card's archive as stored; null or absent when the source is not archived. */
  lifecycle?: SourceLifecycle | null;
  /** The names of the place's other sources. */
  siblings: readonly string[];
  /** The server stored the archive: the card's archive it answered. */
  onSaved: (lifecycle: SourceLifecycle | null) => void;
}) {
  const id = useId();
  const [date, setDate] = useState(lifecycle?.archived_on ?? "");
  const [typed, setTyped] = useState((lifecycle?.preferred ?? []).join(", "));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);
  const entries = preferredEntries(typed);
  const offered = siblings.filter((sibling) => sibling !== name && !entries.includes(sibling));

  const save = async () => {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const answer = await updateKnowledgeSource({ org, namespace }, name, {
        archived_on: date,
        preferred_sources: entries,
      });
      onSaved(answer.card?.lifecycle ?? null);
      setSaved(true);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      <div>
        <Label htmlFor={`${id}on`} className="mb-1 block">
          {ARCHIVED_ON_LABEL}
        </Label>
        <input
          id={`${id}on`}
          type="date"
          value={date}
          aria-describedby={`${id}on-hint`}
          onChange={(e) => {
            setDate(e.target.value);
            setSaved(false);
          }}
        />
        <p id={`${id}on-hint`} className="mt-1 text-xs text-text-muted">
          {ARCHIVED_ON_HINT}
        </p>
      </div>
      <div>
        <TextField
          id={`${id}preferred`}
          label={PREFERRED_LABEL}
          value={typed}
          aria-describedby={`${id}preferred-hint`}
          onChange={(value) => {
            setTyped(value);
            setSaved(false);
          }}
        />
        <p id={`${id}preferred-hint`} className="mt-1 text-xs text-text-muted">
          {PREFERRED_HINT}
        </p>
        {offered.length > 0 && (
          <div className="mt-1 flex flex-wrap gap-1">
            {offered.map((sibling) => (
              <Button
                key={sibling}
                type="secondary"
                htmlType="button"
                onClick={() => setTyped([...entries, sibling].join(", "))}
              >
                {`Add ${sibling}`}
              </Button>
            ))}
          </div>
        )}
      </div>
      {!!error && <Alert role="alert" state="danger" text={humanizeError(error)} />}
      <div className="flex items-center gap-3">
        <BusyButton type="primary" htmlType="button" busy={busy} onClick={() => void save()}>
          {SAVE_ARCHIVE}
        </BusyButton>
        {saved && (
          <span role="status" className="text-sm text-text-muted">
            {ARCHIVE_SAVED}
          </span>
        )}
      </div>
    </div>
  );
}
