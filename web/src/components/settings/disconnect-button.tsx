"use client";

import { Loader2Icon } from "lucide-react";
import { useState } from "react";

import { ConfirmDialog } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";

/** A link-styled "Disconnect"/"Unlink" control guarded by a confirm dialog (design-system §7.4). */
export function DisconnectButton({
  label,
  title,
  description,
  confirmLabel,
  pending,
  onConfirm,
}: {
  label: string;
  title: string;
  description: string;
  confirmLabel: string;
  pending: boolean;
  onConfirm: () => void;
}) {
  const [open, setOpen] = useState(false);

  return (
    <>
      <Button variant="link" className="h-auto px-0 text-ink-2" disabled={pending} onClick={() => setOpen(true)}>
        {pending && <Loader2Icon aria-hidden className="animate-spin" />}
        {label}
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={title}
        description={description}
        confirmLabel={confirmLabel}
        onConfirm={onConfirm}
      />
    </>
  );
}
