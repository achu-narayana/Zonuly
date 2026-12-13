"use client";

/*  The problem box (2026-12-12): a signed-in user reports a problem with screenshots; the team works it on
 *  /admin/reports and the user is emailed when it is resolved. API: jobhunter/accounts/report_routes.py. */

import { API_BASE, api } from "@/lib/api";

export type ReportKind = "problem" | "suggestion" | "other";
export type ReportStatus = "new" | "working" | "resolved";

export const KINDS: { value: ReportKind; label: string; placeholder: string }[] = [
  { value: "problem", label: "Problem", placeholder: "What went wrong? What did you expect to happen?" },
  { value: "suggestion", label: "Suggestion", placeholder: "What would make ZoNuLy better for you?" },
  { value: "other", label: "Other", placeholder: "What's on your mind?" },
];

export type Report = {
  id: string;
  kind: ReportKind;
  kind_label: string;
  message: string;
  page: string | null;
  status: ReportStatus;
  status_text: string;
  created_at: string | null;
  resolved_at: string | null;
  note: string | null;
  images: number;
  saved?: boolean;   // false: it reached the team by email but is not on the Reports page / Profile list
};

export type AdminReport = Report & {
  email: string;
  name: string | null;
  user_agent: string | null;
  working_at: string | null;
  emailed_at: string | null;
  mail_error: string | null;
  admin_mailed: boolean | null;
  screenshots_emailed: number;   // screenshots the file store refused: they are only in the new-report email
};

export type Profile = {
  email: string;
  name: string | null;
  provider: string | null;
  created_at: string | null;
  avatar: string | null;     // the picture's id; it changes with each new picture, so it also busts the cache
};

export const MAX_IMAGES = 3;

export function imageUrl(id: string, n: number) {
  return `${API_BASE}/api/reports/${id}/images/${n}`;
}

export function sendReport(body: { kind: ReportKind; message: string; page: string; images: string[]; name?: string }) {
  return api.post<Report>("/api/reports", body);
}

export function setStatus(id: string, status: ReportStatus, note?: string) {
  return api.post<AdminReport>(`/api/reports/admin/${id}/status`, { status, note });
}

/** Fired after the profile changes, so the header's picture follows without a reload (2026-12-13: a user saved a
 *  picture and the header kept the old one). */
export const PROFILE_CHANGED = "zonuly:profile-changed";

function changed(p: Profile): Profile {
  if (typeof window !== "undefined") window.dispatchEvent(new CustomEvent(PROFILE_CHANGED, { detail: p }));
  return p;
}

export function saveName(name: string) {
  return api.patch<Profile>("/api/auth/profile", { name }).then(changed);
}

export function saveAvatar(image: string) {
  return api.put<Profile>("/api/auth/avatar", { image }).then(changed);
}

/** "Remove photo": the account goes back to its initial. */
export function removeAvatar() {
  return api.del<Profile>("/api/auth/avatar").then(changed);
}

export function avatarUrl(id: string) {
  return `${API_BASE}/api/auth/avatar?v=${encodeURIComponent(id)}`;
}

/** A screenshot made small enough to send: at most 1600 px on its longest side, JPEG. A phone or retina
 *  screenshot of several MB becomes ~100–400 KB; the server refuses anything over 1.5 MB. */
export async function shrink(file: Blob, maxEdge = 1600): Promise<string> {
  if (!file.type.startsWith("image/")) throw new Error("That file isn't an image.");
  const bitmap = await createImageBitmap(file);
  for (const [edge, quality] of [[maxEdge, 0.85], [maxEdge * 0.8, 0.7], [maxEdge * 0.625, 0.6]] as const) {
    const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    const ctx = canvas.getContext("2d");
    if (!ctx) break;
    ctx.fillStyle = "#fff";                       // a transparent PNG would turn black as a JPEG
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const url = canvas.toDataURL("image/jpeg", quality);
    if (url.length * 0.75 < 1_400_000) return url;
  }
  throw new Error("That image is too large even after shrinking it.");
}
