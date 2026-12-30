import { useMutation } from "@tanstack/react-query";
import { ArrowRight, Bot, GitPullRequest, ShieldCheck } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";
import { LogoMark } from "@/components/Logo";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Avatar, Skeleton } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { ROLE_LABEL } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { Role } from "@/lib/types";

const ROLE_HINT: Record<Role, string> = {
  requester: "Raise requests, answer questions, confirm fixes",
  pm: "Approve PRDs, settle requirement conflicts",
  engineer: "Review and merge the agent's pull requests",
  compliance: "Review changes to regulatory controls",
  finance: "Raise requests, decide who may see payment data",
  admin: "Operate the platform and inject failures",
};

type Mode = "signin" | "register" | "forgot" | "reset" | "guest";

function resetToken(): string | null {
  return new URLSearchParams(window.location.search).get("reset");
}

function Field({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      {children}
    </div>
  );
}

function AccountForm({ mode, setMode }: { mode: Exclude<Mode, "guest">; setMode: (m: Mode) => void }) {
  const { authConfig, signedInWithAccount } = useSession();
  const [showNoReset, setShowNoReset] = useState(false);
  const recovery = authConfig?.password_reset ?? false;
  const [form, setForm] = useState({ name: "", email: "", password: "", title: "", department: "" });
  const [notice, setNotice] = useState("");
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const min = authConfig?.password_min ?? 10;

  const submit = useMutation({
    mutationFn: async (): Promise<string | void> => {
      if (mode === "signin") await api.login(form.email, form.password);
      else if (mode === "register") await api.register(form);
      else if (mode === "forgot") return (await api.forgotPassword(form.email)).detail;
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
    },
  });

  const go = (m: Mode) => {
    setMode(m);
    setNotice("");
    setShowNoReset(false);
    submit.reset();
  };
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    setNotice("");
    submit.mutate();
  };

  const heading = { signin: "Sign in", register: "Create an account", forgot: "Reset your password", reset: "Choose a new password" }[mode];
  return (
    <div>
      <h2 className="text-[15px] font-semibold">{heading}</h2>
      {mode === "register" && (
        <p className="mt-1 text-[12.5px] text-fg-subtle">New accounts are requesters. An administrator assigns other roles.</p>
      )}
      {mode === "forgot" && (
        <p className="mt-1 text-[12.5px] text-fg-subtle">Without an email service, the reset link is written to the server log of this installation.</p>
      )}
      {authConfig?.public_mode && (mode === "signin" || mode === "register") && (
        <p className="mt-2 rounded-md border border-border bg-surface-2 px-3 py-2 text-[12.5px] text-fg-muted">
          On this public demo, accounts are temporary and are deleted when the server restarts. The AI agent is switched off here: run Resolver locally for the full workflow.
        </p>
      )}
      <form onSubmit={onSubmit} className="mt-4 space-y-3" noValidate>
        {mode === "register" && (
          <Field id="acc-name" label="Full name">
            <Input id="acc-name" autoComplete="name" required value={form.name} onChange={set("name")} className="w-full" />
          </Field>
        )}
        {mode !== "reset" && (
          <Field id="acc-email" label="Email">
            <Input id="acc-email" type="email" autoComplete="email" required value={form.email} onChange={set("email")} className="w-full" />
          </Field>
        )}
        {mode !== "forgot" && (
          <Field id="acc-password" label={mode === "signin" ? "Password" : `New password (at least ${min} characters)`}>
            <Input id="acc-password" type="password" required minLength={mode === "signin" ? undefined : min}
              autoComplete={mode === "signin" ? "current-password" : "new-password"} value={form.password} onChange={set("password")} className="w-full" />
          </Field>
        )}
        {mode === "register" && (
          <div className="grid gap-3 sm:grid-cols-2">
            <Field id="acc-title" label="Job title (optional)">
              <Input id="acc-title" autoComplete="organization-title" value={form.title} onChange={set("title")} className="w-full" />
            </Field>
            <Field id="acc-department" label="Department (optional)">
              <Input id="acc-department" value={form.department} onChange={set("department")} className="w-full" />
            </Field>
          </div>
        )}
        {submit.error && <p role="alert" className="text-[12.5px] text-danger">{submit.error.message}</p>}
        {notice && <p role="status" className="text-[12.5px] text-success">{notice}</p>}
        <Button type="submit" variant="primary" className="w-full" loading={submit.isPending}>
          {{ signin: "Sign in", register: "Create account", forgot: "Send reset link", reset: "Change password" }[mode]}
        </Button>
      </form>
      <div className="mt-3 flex flex-wrap justify-between gap-2 text-[12.5px]">
        {mode === "signin" ? (
          <>
            {authConfig?.registration !== false && <button type="button" className="text-accent hover:underline" onClick={() => go("register")}>Create an account</button>}
            <button type="button" className="text-fg-muted hover:text-fg hover:underline" aria-expanded={recovery ? undefined : showNoReset}
              onClick={() => (recovery ? go("forgot") : setShowNoReset((v) => !v))}>Forgot password?</button>
          </>
        ) : (
          <button type="button" className="text-accent hover:underline" onClick={() => go("signin")}>Back to sign in</button>
        )}
      </div>
      {mode === "signin" && !recovery && showNoReset && (
        <p role="status" className="mt-2 rounded-md border border-border bg-surface-2 px-3 py-2 text-[12.5px] text-fg-muted">
          {authConfig?.password_reset_note}
        </p>
      )}
    </div>
  );
}

function DemoPersonas({ back }: { back: () => void }) {
  const { users, signIn } = useSession();
  const personas = users.filter((u) => (u.kind ?? "demo") === "demo");
  const groups = (["requester", "pm", "engineer", "compliance", "finance", "admin"] as Role[])
    .map((role) => ({ role, people: personas.filter((u) => u.role === role) }))
    .filter((g) => g.people.length);
  return (
    <div>
      <div className="flex items-start justify-between gap-3">
        <h2 className="text-[15px] font-semibold">Choose a persona</h2>
        <Button size="sm" variant="ghost" onClick={back}>Back to sign in</Button>
      </div>
      <p className="mt-1 text-[12.5px] text-fg-subtle">
        Try the demo without an account: pick a role and explore. Permissions are real: the server checks every action against the role.
      </p>
      <details className="mt-3 rounded-md border border-border px-3 py-2 text-[13px]">
        <summary className="cursor-pointer font-medium">Explore the offline examples</summary>
        <p className="mt-2 text-fg-subtle">Choose an engineer and open the example with a blocked repair. Compare the tests with the outcome check, then inspect the proposed change. The examples are scripted and require no model key.</p>
      </details>
      <div className="mt-5 space-y-4">
        {!personas.length && [0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-12" />)}
        {groups.map((g) => (
          <div key={g.role}>
            <div className="mb-1.5 flex items-baseline justify-between">
              <span className="text-[11.5px] font-semibold uppercase tracking-[0.06em] text-fg-subtle">{ROLE_LABEL[g.role]}</span>
              <span className="hidden text-[11.5px] text-fg-subtle sm:block">{ROLE_HINT[g.role]}</span>
            </div>
            <div className="grid gap-1.5 sm:grid-cols-2">
              {g.people.map((u) => (
                <button key={u.id} onClick={() => signIn(u.id)}
                  className="group flex items-center gap-2.5 rounded-lg border border-border bg-surface px-3 py-2.5 text-left transition-[border-color,background] hover:border-accent/50 hover:bg-surface-2 focus-visible:border-accent">
                  <Avatar name={u.name} id={u.id} size={30} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] font-medium text-fg">{u.name}</span>
                    <span className="block truncate text-[11.5px] text-fg-subtle">{u.title}</span>
                  </span>
                  <ArrowRight className="size-4 text-fg-subtle opacity-0 transition-opacity group-hover:opacity-100" />
                </button>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function SignIn() {
  const { authConfig } = useSession();
  const demo = authConfig?.demo_personas !== false;
  const [mode, setMode] = useState<Mode>(() => (resetToken() ? "reset" : "signin"));

  return (
    <div className="min-h-full overflow-y-auto bg-bg">
      <div className="mx-auto grid min-h-full max-w-6xl items-center gap-12 px-6 py-12 lg:grid-cols-[1.05fr_1fr]">
        <section className="animate-fade-in">
          <div className="flex items-center gap-3">
            <LogoMark size={36} />
            <span className="text-[20px] font-semibold tracking-[-0.02em]">Resolver</span>
          </div>
          <h1 className="mt-8 max-w-lg text-[34px] font-semibold leading-[1.12] tracking-[-0.03em] text-fg md:text-[40px]">
            From a vague request to a verified resolution.
          </h1>
          <p className="mt-4 max-w-md text-[15px] leading-relaxed text-fg-muted">
            An autonomous product and engineering agent. It gathers context, classifies the request, investigates
            code, data and logs, opens pull requests or writes PRDs, and keeps people in the loop for every decision
            that matters.
          </p>
          <ul className="mt-8 space-y-3 text-[13.5px] text-fg-muted">
            {[
              { icon: Bot, text: "Chooses its own path with audited tools, never a fixed questionnaire" },
              { icon: GitPullRequest, text: "Fixes bugs in an isolated workspace, with tests, behind human review" },
              { icon: ShieldCheck, text: "Guardrails in code: no tool can write to production" },
            ].map(({ icon: Icon, text }) => (
              <li key={text} className="flex items-center gap-3">
                <span className="flex size-7 items-center justify-center rounded-md border border-border bg-surface text-accent shadow-soft">
                  <Icon className="size-[15px]" />
                </span>
                {text}
              </li>
            ))}
          </ul>
        </section>

        <section className="animate-pop-in space-y-5 rounded-xl border border-border bg-surface p-5 shadow-pop md:p-6">
          {mode === "guest" && demo ? <DemoPersonas back={() => setMode("signin")} /> : (
            <>
              <AccountForm mode={mode === "guest" ? "signin" : mode} setMode={setMode} />
              {demo && mode === "signin" && (
                <div className="border-t border-border pt-4">
                  <Button className="w-full" onClick={() => setMode("guest")}>Explore as guest</Button>
                  <p className="mt-2 text-center text-[12px] text-fg-subtle">No account needed: try every role with demo personas and example cases.</p>
                </div>
              )}
            </>
          )}
        </section>
      </div>
    </div>
  );
}

