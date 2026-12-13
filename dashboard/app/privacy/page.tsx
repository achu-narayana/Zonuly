import type { Metadata } from "next";
import Link from "next/link";
import { LegalPage } from "@/components/legal";

export const metadata: Metadata = {
  title: "Privacy policy · ZoNuLy",
  description: "What ZoNuLy keeps about you when you sign in, why, where, and how to have it deleted.",
  alternates: { canonical: "/privacy" },
};

export default function PrivacyPage() {
  return (
    <LegalPage title="Privacy policy" updated="13 December 2026">
      <p>
        ZoNuLy (zonuly.tejmul.in) helps engineers find companies that are hiring and people who could refer them. This
        page says what we keep about you when you use the site, and nothing more.
      </p>

      <h2>What we keep</h2>
      <ul>
        <li><strong>Your email address</strong>, to sign you in. With email sign-in we send a one-time code to it.</li>
        <li>
          <strong>With Google sign-in</strong>, Google tells us your name, your email address and that the address is
          verified, plus an account ID that lets us recognise you next time. We ask for nothing else. We don&apos;t
          receive or keep your Google password, contacts, files or any Google access token.
        </li>
        <li><strong>Your name and profile picture</strong>, only if you add them on your Profile page.</li>
        <li><strong>Problem reports</strong> you send us, with any screenshots you attach.</li>
        <li>
          <strong>One sign-in cookie</strong>, which keeps you signed in for up to 30 days. There are no advertising
          or tracking cookies, and no analytics.
        </li>
      </ul>

      <h2>Why</h2>
      <p>
        Only to sign you in, show your profile, and answer and fix the problems you report. We don&apos;t sell or rent your
        data, don&apos;t share it with advertisers, and don&apos;t send marketing email. The only mail we send is your sign-in
        code and replies about your reports.
      </p>

      <h2>Where it is stored</h2>
      <p>
        Accounts, pictures and reports are stored on Zoho Catalyst (India data centre). The website is served by
        Vercel. Sign-in codes are sent through Zoho Mail. These providers hold the data on our behalf and don&apos;t
        use it for anything else.
      </p>

      <h2>Deleting your data</h2>
      <p>
        Sign in and use <strong>Report a problem</strong> to ask for your account to be deleted. We&apos;ll delete
        your account, name, picture and reports within 30 days. You can also remove ZoNuLy&apos;s access from your
        Google account at any time (Google Account → Security → Third-party connections).
      </p>

      <h2>Changes</h2>
      <p>
        If this policy changes, we update this page and its date. See also the <Link href="/terms" className="underline underline-offset-2">terms of use</Link>.
      </p>
    </LegalPage>
  );
}
