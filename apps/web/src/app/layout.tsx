import type { Metadata } from "next";
import "./globals.css";
import { WorkspaceSessionProvider } from "@/components/WorkspaceSessionProvider";
import { WorkspaceQueryProvider } from "@/components/WorkspaceQueryProvider";
import { AnalyticsTracker } from "@/components/AnalyticsTracker";
import { ProductActivityTracker } from "@/components/ProductActivityTracker";
import { AnalyticsConsent } from "@/components/AnalyticsConsent";
import { DeferredFonts } from "@/components/DeferredFonts";
import { homeBootstrapScript } from "@/lib/homeBootstrap";
import { reportBootstrapScript } from "@/lib/reportBootstrap";
import { procurementBootstrapScript } from "@/lib/procurementBootstrap";

export const metadata: Metadata = {
  title: "Cadivor",
  description: "Cadivor engineering intelligence and BOM analysis platform",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  const homeBootstrap = homeBootstrapScript(process.env.NEXT_PUBLIC_API_BASE || "",
    process.env.NODE_ENV === "development" || process.env.NEXT_PUBLIC_ALLOW_LOCAL_API === "1");
  return (
    <html lang="en">
      <head>
        {homeBootstrap && <script async src="/cadivor-home-bootstrap-v2.js" />}
        {homeBootstrap && <script dangerouslySetInnerHTML={{ __html: homeBootstrap }} />}
        {homeBootstrap && <script dangerouslySetInnerHTML={{ __html: procurementBootstrapScript }} />}
        {homeBootstrap && <script dangerouslySetInnerHTML={{ __html: reportBootstrapScript }} />}
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link
          rel="preconnect"
          href="https://fonts.gstatic.com"
          crossOrigin="anonymous"
        />
      </head>
      <body>
        <DeferredFonts />
        <AnalyticsTracker />
        <ProductActivityTracker />
        <AnalyticsConsent />
        <WorkspaceSessionProvider><WorkspaceQueryProvider>{children}</WorkspaceQueryProvider></WorkspaceSessionProvider>
      </body>
    </html>
  );
}
