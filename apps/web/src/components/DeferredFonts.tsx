"use client";

import { useEffect } from "react";

/** Keep the external font stylesheet off the initial document render path. */
export function DeferredFonts() {
  useEffect(() => {
    const id = "cadivor-inter-font";
    if (document.getElementById(id)) return;
    const link = document.createElement("link");
    link.id = id;
    link.rel = "stylesheet";
    link.href = "https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap";
    document.head.appendChild(link);
    // The shared stylesheet remains available across route transitions.
  }, []);
  return null;
}
