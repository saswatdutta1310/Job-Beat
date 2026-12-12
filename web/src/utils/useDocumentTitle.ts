import { useEffect } from "react";

const BASE_TITLE = "Jobbeat — Scheduled Job Forensics";

export function useDocumentTitle(title?: string) {
  useEffect(() => {
    document.title = title ? `${title} — Jobbeat` : BASE_TITLE;
    return () => {
      document.title = BASE_TITLE;
    };
  }, [title]);
}
