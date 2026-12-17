"use client";

/*  The Resume card on Profile (issue #104): upload / replace / remove, the file and when it was read, and every
 *  section read from it as fields you can correct. Your corrections are kept apart from what was read, so uploading
 *  a newer resume never wipes them; "Use what was read" puts one field back. */

import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { useApi } from "@/lib/api";
import {
  RESUME_ACCEPT, readFile, removeResume, saveResumeFields, uploadResume,
  type Education, type Experience, type Project, type ResumeProfile, type ResumeView,
} from "@/lib/resume";
import { relTime } from "@/lib/utils";
import { Badge, Button, ErrorNote, Input, Loading, Panel, PanelHead, Textarea } from "@/components/ui/primitives";

export function ResumeCard() {
  const res = useApi<ResumeView>("/api/auth/resume");
  const [view, setView] = useState<ResumeView | null>(null);
  const [busy, setBusy] = useState<null | "reading" | "removing">(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);      // here, not in the editor: a save remounts the editor
  const input = useRef<HTMLInputElement>(null);
  const shown = view ?? res.data;
  const scoring = shown?.scoring;

  // "scoring your roles…" follows the background run (a few seconds) instead of staying put
  useEffect(() => {
    if (scoring !== "running" && scoring !== "pending") return;
    let tries = 0;
    const t = window.setInterval(() => {
      tries += 1;
      res.reload().then(() => setView(null), () => undefined);
      if (tries >= 20) window.clearInterval(t);
    }, 3000);
    return () => window.clearInterval(t);
  }, [scoring]); // eslint-disable-line react-hooks/exhaustive-deps -- res.reload is stable per path

  async function pick(file: File | undefined) {
    if (!file) return;
    setError(null);
    setNote(null);
    setBusy("reading");
    try {
      setView(await uploadResume(file.name, await readFile(file)));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
      if (input.current) input.current.value = "";
    }
  }

  async function remove() {
    if (!window.confirm("Remove your resume? The file and everything read from it are deleted, and your fit scores go with them.")) return;
    setError(null);
    setBusy("removing");
    try {
      setView(await removeResume());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  const file = shown?.resume ?? null;
  return (
    <Panel className="mb-5">
      <PanelHead
        title="Resume"
        action={
          <div className="flex gap-2">
            <input ref={input} type="file" accept={RESUME_ACCEPT} className="hidden"
              onChange={(e) => void pick(e.target.files?.[0])} />
            <Button size="sm" variant={file ? "quiet" : "primary"} disabled={busy !== null}
              onClick={() => input.current?.click()}>{file ? "Replace" : "Upload resume"}</Button>
            {file ? (
              <Button size="sm" variant="danger" disabled={busy !== null} onClick={() => void remove()}>Remove</Button>
            ) : null}
          </div>
        }
      />
      <div className="space-y-4 px-5 py-4">
        {busy === "reading" ? (
          <p className="text-sm text-ink-2">Reading your resume… this takes a few seconds.</p>
        ) : busy === "removing" ? (
          <p className="text-sm text-ink-2">Removing…</p>
        ) : null}
        {error ? <p role="alert" className="text-sm font-medium text-ink">{error}</p> : null}

        {res.error && !shown ? <ErrorNote message={res.error} onRetry={() => void res.reload()} />
          : !shown ? <Loading rows={2} />
          : !file ? (
            <p className="text-sm text-ink-3">
              Upload your resume (PDF or Word .docx, up to 2 MB) and we&apos;ll fill your profile from it, then rank
              roles by how well they fit <em>you</em>. A scanned image can&apos;t be read: export a text PDF.
            </p>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2 text-[12px] text-ink-3">
                <Badge>{(file.kind ?? "file").toUpperCase()}</Badge>
                <span className="font-mono text-ink-2">{file.name}</span>
                <span>read {relTime(file.parsed_at)}</span>
                {shown.scoring === "running" ? <span>· scoring your roles…</span>
                  : shown.scoring === "ready" ? <span>· your roles are scored</span> : null}
              </div>
              {shown.incomplete ? (
                <p className="border-l-2 border-line-strong pl-3 text-[13px] text-ink-2">
                  Your profile isn&apos;t complete enough to score yet: {shown.incomplete} Add what&apos;s missing below.
                </p>
              ) : null}
              {shown.not_found_in_file ? (
                <p className="text-[12px] text-ink-3">
                  {shown.not_found_in_file} item{shown.not_found_in_file === 1 ? " was" : "s were"} left out because
                  the words weren&apos;t in your file. Add anything we missed below.
                </p>
              ) : null}
              <ProfileEditor key={`${file.parsed_at}|${shown.resume?.updated_at}`} view={shown}
                onSaved={(v, msg) => { setView(v); setNote(msg); }} note={note} />
            </>
          )}
        <p className="text-[12px] leading-relaxed text-ink-3">
          Private to you: we keep the file and what was read from it (not your email or phone number) to score
          roles for you, and send the text once to an AI model to read it. Remove deletes the file and all of it.
        </p>
      </div>
    </Panel>
  );
}

type Field = keyof ResumeProfile;

function ProfileEditor({ view, onSaved, note }: {
  view: ResumeView; onSaved: (v: ResumeView, note: string) => void; note: string | null;
}) {
  const start = view.profile ?? {};
  const [draft, setDraft] = useState<ResumeProfile>(start);
  const [dirty, setDirty] = useState<Set<Field>>(new Set());
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const edited = new Set(view.edited ?? []);

  function set<K extends Field>(k: K, v: ResumeProfile[K]) {
    setDraft((d) => ({ ...d, [k]: v }));
    setDirty((s) => new Set(s).add(k));
    setFailed(null);
  }

  async function save(fields: Partial<Record<Field, unknown>>) {
    setSaving(true);
    setFailed(null);
    try {
      onSaved(await saveResumeFields(fields), "Saved. Your roles are being scored again.");
    } catch (e) {
      setFailed(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  const reset = (k: Field) => (edited.has(k) ? (
    <button type="button" className="text-[11px] text-ink-3 underline" onClick={() => void save({ [k]: null })}>
      Use what was read
    </button>
  ) : null);

  return (
    <div className="space-y-5">
      <Section title="Headline" extra={reset("headline")}>
        <Input value={draft.headline ?? ""} maxLength={200} onChange={(e) => set("headline", e.target.value)} aria-label="Headline" />
      </Section>

      <Section title="Summary" extra={reset("summary")}>
        <Textarea rows={3} value={draft.summary ?? ""} maxLength={2000} aria-label="Summary"
          onChange={(e) => set("summary", e.target.value)} />
      </Section>

      <div className="grid gap-5 sm:grid-cols-[10rem_1fr]">
        <Section title="Years of experience" extra={reset("years_experience")}>
          <Input type="number" min={0} max={60} step={0.5} aria-label="Years of experience"
            value={draft.years_experience ?? ""}
            onChange={(e) => set("years_experience", e.target.value === "" ? null : Number(e.target.value))} />
        </Section>
        <Section title="Roles you're aiming for" extra={reset("target_titles")}>
          <Input value={(draft.target_titles ?? []).join(", ")} aria-label="Roles you're aiming for"
            placeholder="e.g. Frontend Engineer, Full Stack Developer"
            onChange={(e) => set("target_titles", e.target.value.split(","))} />
        </Section>
      </div>

      <Section title="Skills" extra={reset("skills")}>
        <Skills value={draft.skills ?? {}} onChange={(v) => set("skills", v)} />
      </Section>

      <Section title="Experience" extra={reset("experience")}>
        <Rows<Experience>
          rows={draft.experience ?? []} onChange={(v) => set("experience", v)}
          blank={{ title: "", company: "", dates: "", highlights: [] }}
          cols={[["title", "Title"], ["company", "Company"], ["dates", "Dates"]]}
          text={["highlights", "What you did (one per line)"]}
        />
      </Section>

      <Section title="Education" extra={reset("education")}>
        <Rows<Education>
          rows={draft.education ?? []} onChange={(v) => set("education", v)}
          blank={{ degree: "", institution: "", years: "" }}
          cols={[["degree", "Degree"], ["institution", "Institution"], ["years", "Years"]]}
        />
      </Section>

      <Section title="Projects" extra={reset("projects")}>
        <Rows<Project>
          rows={draft.projects ?? []} onChange={(v) => set("projects", v)}
          blank={{ name: "", description: "", tech: [] }}
          cols={[["name", "Name"], ["description", "What it is"]]}
        />
      </Section>

      <Section title="Links" extra={reset("links")}>
        <Textarea rows={3} value={(draft.links ?? []).join("\n")} aria-label="Links, one per line"
          onChange={(e) => set("links", e.target.value.split("\n"))} />
      </Section>

      <div className="flex items-center gap-3">
        <Button size="md" variant="primary" disabled={saving || dirty.size === 0}
          onClick={() => void save(Object.fromEntries([...dirty].map((k) => [k, tidy(k, draft[k])])))}>
          {saving ? "Saving…" : "Save changes"}
        </Button>
        {failed ? <span role="alert" className="text-[12px] font-medium text-ink">{failed}</span>
          : note ? <span className="text-[12px] text-ink-3">{note}</span> : null}
      </div>
    </div>
  );
}

/** Blank lines are kept while typing (or Enter could never start a new line) and dropped when saving. */
function tidy(k: Field, v: unknown): unknown {
  const lines = (xs: unknown) => (Array.isArray(xs) ? xs.map((x) => String(x).trim()).filter(Boolean) : xs);
  if (k === "links" || k === "target_titles") return lines(v);
  if (k === "experience" && Array.isArray(v)) return v.map((r: Experience) => ({ ...r, highlights: lines(r.highlights) }));
  return v ?? null;
}

function Section({ title, extra, children }: { title: string; extra?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <div className="eyebrow">{title}</div>
        {extra}
      </div>
      {children}
    </div>
  );
}

function Skills({ value, onChange }: { value: Record<string, string[]>; onChange: (v: Record<string, string[]>) => void }) {
  const [adding, setAdding] = useState("");
  const all = Object.entries(value).flatMap(([g, items]) => items.map((s) => ({ g, s })));

  function drop(g: string, s: string) {
    onChange({ ...value, [g]: (value[g] ?? []).filter((x) => x !== s) });
  }
  function add() {
    const words = adding.split(",").map((w) => w.trim()).filter(Boolean);
    const known = new Set(all.map((x) => x.s.toLowerCase()));
    const fresh = words.filter((w) => !known.has(w.toLowerCase()));
    if (fresh.length) onChange({ ...value, other: [...(value.other ?? []), ...fresh] });
    setAdding("");
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1.5">
        {all.length ? all.map(({ g, s }) => (
          <span key={`${g}:${s}`} className="inline-flex items-center gap-1 rounded-sm border border-line px-2 py-0.5 text-[12px] text-ink">
            {s}
            <button type="button" aria-label={`Remove ${s}`} className="text-ink-3 hover:text-ink" onClick={() => drop(g, s)}>
              <X className="h-3 w-3" />
            </button>
          </span>
        )) : <span className="text-[12px] text-ink-3">No skills yet.</span>}
      </div>
      <div className="flex gap-2">
        <Input value={adding} placeholder="Add skills, separated by commas" aria-label="Add skills" className="max-w-sm"
          onChange={(e) => setAdding(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }} />
        <Button size="sm" variant="quiet" disabled={!adding.trim()} onClick={add}>Add</Button>
      </div>
    </div>
  );
}

type Row = Record<string, unknown>;

function Rows<T extends Row>({ rows, onChange, blank, cols, text }: {
  rows: T[];
  onChange: (v: T[]) => void;
  blank: T;
  cols: [keyof T & string, string][];
  text?: [keyof T & string, string];
}) {
  function edit(i: number, k: keyof T & string, v: unknown) {
    onChange(rows.map((r, j) => (j === i ? { ...r, [k]: v } : r)));
  }
  return (
    <div className="space-y-3">
      {rows.map((r, i) => (
        <div key={i} className="space-y-2 rounded-sm border border-line p-3">
          <div className="flex flex-wrap gap-2">
            {cols.map(([k, label]) => (
              <Input key={k} value={String(r[k] ?? "")} placeholder={label} aria-label={label} className="min-w-[10rem] flex-1"
                onChange={(e) => edit(i, k, e.target.value)} />
            ))}
            <Button size="sm" variant="ghost" aria-label="Remove this entry"
              onClick={() => onChange(rows.filter((_, j) => j !== i))}><X className="h-3.5 w-3.5" /></Button>
          </div>
          {text ? (
            <Textarea rows={3} aria-label={text[1]} placeholder={text[1]}
              value={(Array.isArray(r[text[0]]) ? (r[text[0]] as string[]) : []).join("\n")}
              onChange={(e) => edit(i, text[0], e.target.value.split("\n"))} />
          ) : null}
        </div>
      ))}
      <Button size="sm" variant="quiet" onClick={() => onChange([...rows, { ...blank }])}>Add</Button>
    </div>
  );
}
