import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Sparkles } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/input";
import { Dialog, DialogContent } from "@/components/ui/overlay";
import { Kbd } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { usePublicMode } from "@/lib/hooks";

export const EXAMPLE_REQUESTS = [
  "The collection dashboard is showing incorrect numbers.",
  "We need AI to improve agent productivity.",
  "The system is not allowing agents to call customers after 7 PM. Please fix this.",
  "Customers are not receiving WhatsApp messages.",
  "We need an option to download reports.",
];

export function NewCaseDialog({ open, onOpenChange, initialText = "" }:
  { open: boolean; onOpenChange: (o: boolean) => void; initialText?: string }) {
  const [text, setText] = useState(initialText);
  const navigate = useNavigate();
  const qc = useQueryClient();
  useEffect(() => {
    if (open) setText(initialText);
  }, [open, initialText]);

  const agentOff = usePublicMode();
  const create = useMutation({
    mutationFn: () => api.createCase(text.trim()),
    onSuccess: ({ id }) => {
      toast.success(`Case #${id} created`, { description: agentOff ? "Saved. The agent is switched off on this public demo." : "Resolver is reading your request." });
      qc.invalidateQueries({ queryKey: ["cases"] });
      onOpenChange(false);
      navigate(`/cases/${id}`);
    },
    onError: (e: Error) => toast.error("Could not create the case", { description: e.message }),
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        title="New request"
        description="Describe the problem or need in your own words. Resolver asks for anything it cannot find out itself."
        className="max-w-xl"
        footer={
          <>
            <span className="mr-auto hidden items-center gap-1 text-xs text-fg-subtle sm:flex"><Kbd>Ctrl</Kbd><Kbd>Enter</Kbd> to submit</span>
            <Button variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button variant="primary" loading={create.isPending} disabled={!text.trim()} onClick={() => create.mutate()}>
              Raise request <ArrowRight />
            </Button>
          </>
        }
      >
        {agentOff && (
          <p className="mb-3 rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-sm text-fg">
            The AI agent is switched off on this public demo: your request is saved to your temporary account, but nobody will investigate or answer it. Run Resolver locally for the full workflow.
          </p>
        )}
        <Textarea autoFocus value={text} onChange={(e) => setText(e.target.value)} rows={5} maxLength={20000}
          placeholder="e.g. The collection dashboard total for yesterday does not match the finance ledger."
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && text.trim()) create.mutate();
          }} />
        <p className="mb-2 mt-4 flex items-center gap-1.5 text-xs font-medium text-fg-subtle"><Sparkles className="size-3.5" /> Try an example</p>
        <div className="flex flex-wrap gap-1.5">
          {EXAMPLE_REQUESTS.map((ex) => (
            <button key={ex} onClick={() => setText(ex)}
              className="rounded-md border border-border bg-surface-2 px-2.5 py-1 text-left text-xs text-fg-muted transition-colors hover:border-border-strong hover:text-fg">
              {ex}
            </button>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
