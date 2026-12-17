"use client";

/*  Your resume (issue #104): upload it, see what was read, correct it, or remove it.
 *  API: jobhunter/accounts/resume_routes.py — PUT / GET / PATCH / DELETE /api/auth/resume. */

import { api } from "@/lib/api";

export const MAX_RESUME_BYTES = 2_000_000;
export const RESUME_ACCEPT =
  ".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain";

export type Experience = { title?: string | null; company?: string | null; dates?: string | null; highlights?: string[] };
export type Education = { degree?: string | null; institution?: string | null; years?: string | null; grade?: string | null };
export type Project = { name?: string | null; description?: string | null; tech?: string[]; url?: string | null };

export type ResumeProfile = {
  name?: string | null;
  headline?: string | null;
  summary?: string | null;
  years_experience?: number | null;
  links?: string[];
  education?: Education[];
  experience?: Experience[];
  projects?: Project[];
  skills?: Record<string, string[]>;
  strengths?: string[];
  target_titles?: string[];
};

export type ResumeView = {
  resume: { name: string | null; size: number | null; kind: string | null; parsed_at: string | null; updated_at: string | null } | null;
  profile?: ResumeProfile;
  parsed?: ResumeProfile;
  edited?: string[];
  incomplete?: string | null;           // why the profile can't be scored yet (too few skills), or null
  scoring?: "running" | "ready" | "pending";
  not_found_in_file?: number;           // names the reader gave that weren't in the file, left out
  deleted?: boolean;
};

/** The file as a data: URL — the server reads the type from the bytes, never from the name. */
export function readFile(file: File): Promise<string> {
  if (file.size > MAX_RESUME_BYTES) {
    return Promise.reject(new Error("That file is over 2 MB. Please upload a smaller PDF or .docx."));
  }
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result));
    r.onerror = () => reject(new Error("That file couldn't be read."));
    r.readAsDataURL(file);
  });
}

export function uploadResume(name: string, data: string) {
  return api.put<ResumeView>("/api/auth/resume", { name, data });
}

/** Corrections: a field set to null goes back to what was read from the file. */
export function saveResumeFields(fields: Partial<Record<keyof ResumeProfile, unknown>>) {
  return api.patch<ResumeView>("/api/auth/resume", { fields });
}

export function removeResume() {
  return api.del<ResumeView>("/api/auth/resume");
}
