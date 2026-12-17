"use client";

/*  Issue #103/#104: a signed-in user's fit is scored against their own resume. When there is none yet (or it is
 *  still being scored) the API says so — `needs_resume` / `scoring_pending` — instead of showing someone else's
 *  numbers; this line says it on the page and points at the upload. */

import Link from "next/link";

export type Personal = { personal?: boolean; needs_resume?: boolean; scoring_pending?: boolean; message?: string };

export function PersonalNote({ data, className = "mb-4" }: { data: Personal | null | undefined; className?: string }) {
  if (!data?.personal || !(data.needs_resume || data.scoring_pending)) return null;
  return (
    <div role="status" className={`${className} rounded-sm border border-line bg-surface px-4 py-3 text-sm text-ink-2`}>
      {data.needs_resume ? (
        <>
          {data.message ?? "Upload your resume to see how well you fit."}{" "}
          <Link href="/profile" className="text-ink underline">Upload it on your Profile</Link>.
        </>
      ) : (
        <>{data.message ?? "Your resume is in. Your scores appear in a minute."}</>
      )}
    </div>
  );
}
