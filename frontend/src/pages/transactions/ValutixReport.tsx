import { useState } from "react";
import { useTranslation } from "react-i18next";

import { apiGet, getErrorMessage } from "@shared/api/http";
import { Button } from "@shared/ui/Button";
import { DialogHeader } from "@shared/ui/glass/DialogHeader";
import { Modal } from "@shared/ui/Modal";

interface ReportPage {
  total_received_rub: string;
  completed_payments: number;
  next_cursor: number | null;
}

export function ValutixReport() {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [result, setResult] = useState<{ total: number; count: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    setBusy(true);
    setResult(null);
    setError("");
    try {
      let cursor: number | null = 0;
      let total = 0;
      let count = 0;
      while (cursor !== null) {
        const query = new URLSearchParams({ from_day: from, through_day: to, cursor: String(cursor) });
        const page: ReportPage = await apiGet<ReportPage>("/transactions/valutix-report/days?" + query);
        total += Number(page.total_received_rub);
        count += page.completed_payments;
        cursor = page.next_cursor;
      }
      setResult({ total, count });
    } catch (reason) {
      setError(getErrorMessage(reason, t("transactions.valutix.error")));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button variant="glass" onClick={() => setOpen(true)}>{t("transactions.valutix.title")}</Button>
      {open && (
        <Modal onClose={() => { if (!busy) setOpen(false); }} size="sm">
          <DialogHeader title={t("transactions.valutix.title")} />
          <div className="flex flex-col gap-3 p-4">
            <label className="flex justify-between gap-3">
              {t("transactions.valutix.from")}
              <input type="date" value={from} disabled={busy} onChange={(event) => setFrom(event.target.value)} />
            </label>
            <label className="flex justify-between gap-3">
              {t("transactions.valutix.to")}
              <input type="date" value={to} min={from} disabled={busy} onChange={(event) => setTo(event.target.value)} />
            </label>
            {error && <p role="alert">{error}</p>}
            {result && (
              <dl className="grid grid-cols-2 gap-2">
                <dt>{t("transactions.valutix.received")}</dt>
                <dd>{new Intl.NumberFormat(i18n.language, { style: "currency", currency: "RUB" }).format(result.total)}</dd>
                <dt>{t("transactions.valutix.count")}</dt>
                <dd>{result.count}</dd>
              </dl>
            )}
            <Button variant="glassAccent" disabled={busy || !from || !to || to < from} onClick={() => void load()}>
              {busy ? t("transactions.valutix.loading") : t("transactions.valutix.load")}
            </Button>
          </div>
        </Modal>
      )}
    </>
  );
}
