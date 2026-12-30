import { useMutation } from "@tanstack/react-query";
import { ArrowLeft, ArrowRight, Eye, EyeOff, GitPullRequest, Search, ShieldCheck } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";
import { LogoMark } from "@/components/Logo";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Avatar, Badge, Skeleton } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { ROLE_LABEL } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { Role } from "@/lib/types";
import { cn } from "@/lib/utils";

const ROLE_HINT: Record<Role, string> = {
  requester: "Raises requests, answers questions, confirms fixes",
  pm: "Approves PRDs, settles requirement conflicts",
  engineer: "Reviews and merges the agent's pull requests",
  compliance: "Reviews changes to regulatory controls",
  finance: "Raises requests, decides who may see payment data",
  admin: "Operates the platform and injects failures",
};
const ROLE_ORDER: Role[] = ["requester", "pm", "engineer", "compliance", "finance", "admin"];
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]{2,}$/;
const FIELD = "h-10 w-full text-base";

type Mode = "signin" | "register" | "forgot" | "reset" | "guest";

function resetToken(): string | null {
  return new URLSearchParams(window.location.search).get("reset");
}

function Field({ id, label, error, children }: { id: string; label: string; error?: string; children: ReactNode }) {
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      {children}
      {error && <p id={`${id}-error`} className="mt-1.5 text-xs text-danger">{error}</p>}
    </div>
  );
}

function PasswordInput({ id, value, onChange, onBlur, autoComplete, error }:
  { id: string; value: string; onChange: (v: string) => void; onBlur: () => void; autoComplete: string; error?: string }) {
  const [shown, setShown] = useState(false);
  return (
    <div className="relative">
      <Input id={id} type={shown ? "text" : "password"} required autoComplete={autoComplete} value={value}
        onChange={(e) => onChange(e.target.value)} onBlur={onBlur}
        aria-invalid={error ? true : undefined} aria-describedby={error ? `${id}-error` : undefined} className={cn(FIELD, "pr-10")} />
      {/* The button's name avoids the word "password" so the field keeps a unique accessible name. */}
      <button type="button" onClick={() => setShown((s) => !s)} aria-pressed={shown} aria-controls={id}
        aria-label={shown ? "Hide what you typed" : "Show what you typed"}
        className="absolute inset-y-0 right-0 flex w-10 items-center justify-center rounded-r-md text-fg-subtle hover:text-fg">
        {shown ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
      </button>
    </div>
  );
}

function AccountForm({ mode, setMode }: { mode: Exclude<Mode, "guest">; setMode: (m: Mode) => void }) {
  const { authConfig, signedInWithAccount } = useSession();
  const [form, setForm] = useState({ name: "", email: "", password: "", title: "", department: "" });
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const [notice, setNotice] = useState("");
  const [showNoReset, setShowNoReset] = useState(false);
  const recovery = authConfig?.password_reset ?? false;
  const min = authConfig?.password_min ?? 10;
  const set = (k: keyof typeof form) => (v: string) => setForm((f) => ({ ...f, [k]: v }));
  const touch = (k: string) => () => setTouched((t) => ({ ...t, [k]: true }));

  // Checked here for quick feedback only; the server checks everything again and has the final word.
  const errors = {
    name: mode === "register" && !form.name.trim() ? "Enter your name." : "",
    email: mode !== "reset" && !EMAIL.test(form.email.trim()) ? "Enter an email address such as name@company.com." : "",
    password: mode === "forgot" ? "" : mode === "signin" ? (form.password ? "" : "Enter your password.")
      : form.password.length < min ? `Use at least ${min} characters.` : "",
  };
  const shown = (k: keyof typeof errors) => (touched[k] ? errors[k] : "");

  const submit = useMutation({
    mutationFn: async (): Promise<string | void> => {
      if (mode === "signin") await api.login(form.email.trim(), form.password);
      else if (mode === "register") await api.register({ ...form, email: form.email.trim() });
      else if (mode === "forgot") return (await api.forgotPassword(form.email.trim())).detail;
      else {
        await api.resetPassword(resetToken() ?? "", form.password);
        window.history.replaceState(null, "", window.location.pathname);
        return "Your password has been changed. Sign in with the new one.";
      }
    },
    onSuccess: (message) => {
      if (mode === "signin" || mode === "register") return signedInWithAccount();
      setNotice(message ?? "");
      if (mode === "reset") setMode("signin");
      setForm((f) => ({ ...f, password: "" }));
      setTouched({});
    },
  });

  const go = (m: Mode) => {
    setMode(m);
    setNotice("");
    setShowNoReset(false);
    setTouched({});
    submit.reset();
  };
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    setNotice("");
    setTouched({ name: true, email: true, password: true });
    if (Object.values(errors).some(Boolean) || submit.isPending) return;
    submit.mutate();
  };

  const heading = { signin: "Sign in", register: "Create an account", forgot: "Reset your password", reset: "Choose a new password" }[mode];
  const intro = {
    signin: "Sign in to follow your requests.",
    register: "New accounts are requesters. An administrator assigns other roles.",
    forgot: "Without an email service, the reset link is written to the server log of this installation.",
    reset: "Choose a password you have not used here before.",
  }[mode];
  return (
    <div>
      <h2 className="text-xl font-semibold tracking-[-0.02em]">{heading}</h2>
      <p className="mt-1 text-sm text-fg-muted">{intro}</p>
      {authConfig?.public_mode && (mode === "signin" || mode === "register") && (
        <p className="mt-4 rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-sm text-fg">
          On this public demo, accounts are temporary and are deleted when the server restarts. The AI agent is switched off here: run Resolver locally for the full workflow.
        </p>
      )}
      <form onSubmit={onSubmit} className="mt-5 space-y-4" noValidate>
        {mode === "register" && (
          <Field id="acc-name" label="Full name" error={shown("name")}>
            <Input id="acc-name" autoComplete="name" required value={form.name} onChange={(e) => set("name")(e.target.value)} onBlur={touch("name")}
              aria-invalid={shown("name") ? true : undefined} aria-describedby={shown("name") ? "acc-name-error" : undefined} className={FIELD} />
          </Field>
        )}
        {mode !== "reset" && (
          <Field id="acc-email" label="Email" error={shown("email")}>
            <Input id="acc-email" type="email" autoComplete="email" required value={form.email} onChange={(e) => set("email")(e.target.value)} onBlur={touch("email")}
              aria-invalid={shown("email") ? true : undefined} aria-describedby={shown("email") ? "acc-email-error" : undefined} className={FIELD} />
          </Field>
        )}
        {mode !== "forgot" && (
          <Field id="acc-password" label={mode === "signin" ? "Password" : `New password (at least ${min} characters)`} error={shown("password")}>
            <PasswordInput id="acc-password" value={form.password} onChange={set("password")} onBlur={touch("password")} error={shown("password")}
              autoComplete={mode === "signin" ? "current-password" : "new-password"} />
          </Field>
        )}
        {mode === "register" && (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="acc-title" label="Job title (optional)">
              <Input id="acc-title" autoComplete="organization-title" value={form.title} onChange={(e) => set("title")(e.target.value)} className={FIELD} />
            </Field>
            <Field id="acc-department" label="Department (optional)">
              <Input id="acc-department" value={form.department} onChange={(e) => set("department")(e.target.value)} className={FIELD} />
            </Field>
          </div>
        )}
        {submit.error && <p role="alert" className="rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">{submit.error.message}</p>}
        {notice && <p role="status" className="rounded-md border border-success/30 bg-success/10 px-3 py-2 text-sm text-success">{notice}</p>}
        <Button type="submit" variant="primary" size="lg" className="h-10 w-full" loading={submit.isPending}>
          {{ signin: "Sign in", register: "Create account", forgot: "Send reset link", reset: "Change password" }[mode]}
        </Button>
      </form>
      <div className="mt-4 flex flex-wrap items-center justify-between gap-2 text-sm">
        {mode === "signin" ? (
          <>
            {authConfig?.registration !== false && (
              <span className="text-fg-muted">New here? <button type="button" className="font-medium text-accent hover:underline" onClick={() => go("register")}>Create an account</button></span>
            )}
            <button type="button" className="text-fg-muted hover:text-fg hover:underline" aria-expanded={recovery ? undefined : showNoReset}
              onClick={() => (recovery ? go("forgot") : setShowNoReset((v) => !v))}>Forgot password?</button>
          </>
        ) : (
          <button type="button" className="inline-flex items-center gap-1 font-medium text-accent hover:underline" onClick={() => go("signin")}>
            <ArrowLeft className="size-3.5" />Back to sign in
          </button>
        )}
      </div>
      {mode === "signin" && !recovery && showNoReset && (
        <p role="status" className="mt-3 rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-fg-muted">
          {authConfig?.password_reset_note}
        </p>
      )}
    </div>
  );
}

function DemoPersonas({ back }: { back: () => void }) {
  const { users, signIn, authConfig } = useSession();
  const personas = users.filter((u) => (u.kind ?? "demo") === "demo")
    .sort((a, b) => ROLE_ORDER.indexOf(a.role) - ROLE_ORDER.indexOf(b.role) || a.name.localeCompare(b.name));
  return (
    <div>
      <button type="button" onClick={back} className="mb-4 inline-flex items-center gap-1 text-sm font-medium text-accent hover:underline">
        <ArrowLeft className="size-3.5" />Back to sign in
      </button>
      <h2 className="text-xl font-semibold tracking-[-0.02em]">Choose a persona</h2>
      <p className="mt-1 text-sm text-fg-muted">
        Explore without an account. Each persona is a role with real permissions: the server checks every action. Guest visits are not saved to an account.
      </p>
      <ul className="mt-3 space-y-1.5 text-sm text-fg-muted">
        <li className="flex gap-2"><span aria-hidden className="text-accent">•</span>
          <span>Example cases at different stages: a feature request with an approved PRD and tickets, a repair blocked by its outcome check, and an escalation.</span></li>
        <li className="flex gap-2"><span aria-hidden className="text-accent">•</span>
          <span>{authConfig?.public_mode ? "On this public demo, guests can look around but cannot change anything."
            : "Switch persona at any time from the account menu at the bottom of the sidebar."}</span></li>
      </ul>
      <div className="mt-5 grid auto-rows-fr gap-2 sm:grid-cols-2">
        {!personas.length && [0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-[96px] rounded-lg" />)}
        {personas.map((u) => (
          <button key={u.id} onClick={() => signIn(u.id)}
            className="group flex h-full flex-col items-start gap-2.5 rounded-lg border border-border bg-surface p-3 text-left transition-[border-color,background] hover:border-accent/50 hover:bg-surface-2 focus-visible:border-accent">
            <span className="flex w-full items-start gap-2.5">
              <Avatar name={u.name} id={u.id} size={32} />
              <span className="min-w-0 flex-1">
                <span className="block text-base font-medium leading-5 text-fg">{u.name}</span>
                <span className="mt-0.5 block text-xs text-fg-subtle">{u.title}</span>
              </span>
              <ArrowRight className="mt-1 size-4 shrink-0 text-fg-subtle opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100" />
            </span>
            <span className="flex flex-col items-start gap-1">
              <Badge tone="accent">{ROLE_LABEL[u.role]}</Badge>
              <span className="text-xs text-fg-muted">{ROLE_HINT[u.role]}</span>
            </span>
          </button>
        ))}
      </div>
      <details className="mt-4 rounded-md border border-border px-3 py-2 text-sm">
        <summary className="cursor-pointer font-medium">Where to start</summary>
        <p className="mt-2 text-fg-muted">Choose an engineer and open the example with a blocked repair. Compare the tests with the outcome check, then inspect the proposed change. The examples are scripted and need no model key.</p>
      </details>
    </div>
  );
}

export default function SignIn() {
  const { authConfig } = useSession();
  const demo = authConfig?.demo_personas !== false;
  const [mode, setMode] = useState<Mode>(() => (resetToken() ? "reset" : "signin"));
  const guest = mode === "guest" && demo;

  return (
    <div className="h-full overflow-y-auto bg-bg">
      <div className={cn("mx-auto grid min-h-full max-w-6xl items-center gap-10 px-5 py-10 md:px-8 lg:gap-16",
        guest ? "lg:grid-cols-[minmax(0,0.75fr)_minmax(0,1.25fr)]" : "lg:grid-cols-[minmax(0,1fr)_440px]")}>
        <section className="animate-fade-in">
          <div className="flex items-center gap-2.5">
            <LogoMark size={32} />
            <span className="text-lg font-semibold tracking-[-0.02em]">Resolver</span>
          </div>
          <h1 className="mt-8 max-w-md text-2xl font-semibold tracking-[-0.03em] text-fg md:text-3xl">
            From a vague request to a verified resolution.
          </h1>
          <p className="mt-4 max-w-md text-md text-fg-muted">
            An AI agent for product and engineering requests. It investigates, proposes a fix or a PRD, and waits for people to approve what matters.
          </p>
          <ul className="mt-7 hidden space-y-3 text-sm text-fg-muted sm:block">
            {[
              { icon: Search, text: "Investigates code, data and logs with audited tools" },
              { icon: GitPullRequest, text: "Fixes bugs in an isolated workspace, behind human review" },
              { icon: ShieldCheck, text: "No tool can write to production" },
            ].map(({ icon: Icon, text }) => (
              <li key={text} className="flex items-center gap-3">
                <span className="flex size-7 shrink-0 items-center justify-center rounded-md border border-border bg-surface text-accent shadow-soft">
                  <Icon className="size-[15px]" />
                </span>
                {text}
              </li>
            ))}
          </ul>
        </section>

        <section className="animate-pop-in rounded-xl border border-border bg-surface p-6 shadow-pop md:p-8">
          {guest ? <DemoPersonas back={() => setMode("signin")} /> : (
            <>
              <AccountForm mode={mode === "guest" ? "signin" : mode} setMode={setMode} />
              {demo && mode === "signin" && (
                <div className="mt-6 border-t border-border pt-5">
                  <Button size="lg" className="h-10 w-full" onClick={() => setMode("guest")}>Explore as guest</Button>
                  <p className="mt-2 text-center text-xs text-fg-subtle">No account needed: try every role with demo personas and example cases.</p>
                </div>
              )}
            </>
          )}
        </section>
      </div>
    </div>
  );
}
