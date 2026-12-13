import type { Metadata } from "next";
import { Azeret_Mono, Bricolage_Grotesque, Inter_Tight } from "next/font/google";
import "./globals.css";
import { SITE_URL } from "@/lib/public-api";

// Display: a variable grotesque with actual opinions in its letterforms, used only at
// headline sizes so its character reads without shouting.
const display = Bricolage_Grotesque({ subsets: ["latin"], variable: "--font-bricolage", display: "swap" });

// Body: Inter Tight rather than Inter — narrower, so a dense chart fits more per row
// without dropping below a readable size.
const body = Inter_Tight({ subsets: ["latin"], variable: "--font-inter-tight", display: "swap" });

// Data: every figure, plate number and stage code. Azeret has the squared-off
// instrument feel a chart's marginalia wants, and real tabular figures.
const mono = Azeret_Mono({ subsets: ["latin"], variable: "--font-azeret", display: "swap" });

const DESCRIPTION =
  "Fresher and early-career software jobs — remote jobs you can do from India, visa-sponsored roles abroad, " +
  "internships — read from company job boards, with the person who could refer you.";

/* 2026-12-11 (search): one title per page (the template), a real description, social cards, and — for Search
   Console — a verification tag when NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION is set in the hosting project. */
export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: { default: "ZoNuLy — software jobs for freshers, and who can refer you", template: "%s · ZoNuLy" },
  description: DESCRIPTION,
  applicationName: "ZoNuLy",
  keywords: [
    "fresher jobs", "software jobs for freshers", "remote jobs India", "remote software jobs from India",
    "visa sponsorship jobs", "entry level software engineer jobs", "SDE 1 jobs", "internships", "job referral",
    "AI engineer jobs", "job portal for freshers",
  ],
  alternates: { canonical: "/" },
  openGraph: { type: "website", siteName: "ZoNuLy", url: SITE_URL, title: "ZoNuLy — jobs for freshers, and who can refer you", description: DESCRIPTION },
  twitter: { card: "summary_large_image", title: "ZoNuLy — jobs for freshers, and who can refer you", description: DESCRIPTION },
  robots: { index: true, follow: true },
  ...(process.env.NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION
    ? { verification: { google: process.env.NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION } }
    : {}),
};

/* Who the site is and how to search it (schema.org), on every page */
const SITE_LD = JSON.stringify([
  { "@context": "https://schema.org", "@type": "Organization", name: "ZoNuLy", url: SITE_URL, logo: `${SITE_URL}/logo.svg` },
  {
    "@context": "https://schema.org",
    "@type": "WebSite",
    name: "ZoNuLy",
    url: SITE_URL,
    potentialAction: {
      "@type": "SearchAction",
      target: { "@type": "EntryPoint", urlTemplate: `${SITE_URL}/jobs?q={search_term_string}` },
      "query-input": "required name=search_term_string",
    },
  },
]);

// Applied before first paint so a dark-mode reader never gets a white flash. It reads
// the stored choice, falls back to the OS, and never throws in a locked-down browser.
const THEME_BOOT = `(function(){try{var t=localStorage.getItem("zonuly-theme");
if(!t){t=window.matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light";}
if(t==="dark")document.documentElement.classList.add("dark");}catch(e){}})();`;

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${display.variable} ${body.variable} ${mono.variable} h-full antialiased`} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT }} />
        <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: SITE_LD }} />
      </head>
      <body className="min-h-full">
        {children}
      </body>
    </html>
  );
}
