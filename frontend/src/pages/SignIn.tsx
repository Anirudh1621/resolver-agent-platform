import { ArrowRight, Bot, GitPullRequest, ShieldCheck } from "lucide-react";
import { LogoMark } from "@/components/Logo";
import { Avatar, Skeleton } from "@/components/ui/primitives";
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

export default function SignIn() {
  const { users, signIn } = useSession();
  const groups = (["requester", "pm", "engineer", "compliance", "finance", "admin"] as Role[])
    .map((role) => ({ role, people: users.filter((u) => u.role === role) }))
    .filter((g) => g.people.length);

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

        <section className="animate-pop-in rounded-xl border border-border bg-surface p-5 shadow-pop md:p-6">
          <h2 className="text-[15px] font-semibold">Choose a persona</h2>
          <p className="mt-1 text-[12.5px] text-fg-subtle">
            Sign-in is simplified to persona selection. Permissions are real: the server checks every action against the role.
          </p>
          <details className="mt-3 rounded-md border border-border px-3 py-2 text-[13px]">
            <summary className="cursor-pointer font-medium">Explore the offline examples</summary>
            <p className="mt-2 text-fg-subtle">Choose an engineer and open the example with a blocked repair. Compare the tests with the outcome check, then inspect the proposed change. The examples are scripted and require no model key.</p>
          </details>
          <div className="mt-5 space-y-4">
            {!users.length && [0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-12" />)}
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
        </section>
      </div>
    </div>
  );
}
