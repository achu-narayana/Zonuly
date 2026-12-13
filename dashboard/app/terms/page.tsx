import type { Metadata } from "next";
import Link from "next/link";
import { LegalPage } from "@/components/legal";

export const metadata: Metadata = {
  title: "Terms of use · ZoNuLy",
  description: "The terms for using ZoNuLy.",
  alternates: { canonical: "/terms" },
};

export default function TermsPage() {
  return (
    <LegalPage title="Terms of use" updated="13 December 2026">
      <p>By signing in to ZoNuLy (zonuly.tejmul.in) you agree to these terms.</p>

      <h2>The service</h2>
      <p>
        ZoNuLy lists companies, open roles and public information gathered from public pages, to help you decide where
        to apply and whom to ask for a referral. It is provided as is, and it is free. We try to keep it accurate, but
        listings can be out of date or wrong, so check a role on the company&apos;s own page before you act on it.
      </p>

      <h2>Using it fairly</h2>
      <ul>
        <li>Use it for your own job search.</li>
        <li>Don&apos;t scrape or resell the site, overload it, or try to get into other people&apos;s accounts.</li>
        <li>Be respectful when you contact anyone you find through it. Never send spam.</li>
      </ul>

      <h2>Your account</h2>
      <p>
        Keep your sign-in codes to yourself. We may suspend an account that breaks these terms. You can ask for your
        account to be deleted at any time, as the <Link href="/privacy" className="underline underline-offset-2">privacy policy</Link> explains.
      </p>

      <h2>Changes</h2>
      <p>We may update these terms. The date at the top shows the latest version.</p>
    </LegalPage>
  );
}
