import { useMutation, useQueryClient } from "@tanstack/react-query";
import { KeyRound, UserRound } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/PageHeader";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Avatar, Badge, Card, CardHeader, EmptyState } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { absoluteTime, ROLE_LABEL } from "@/lib/format";
import { useDocumentTitle } from "@/lib/hooks";
import { useSession } from "@/lib/session";

function Profile() {
  const { me } = useSession();
  const qc = useQueryClient();
  const [form, setForm] = useState({ name: me?.name ?? "", title: me?.title ?? "", department: me?.department ?? "" });
  const save = useMutation({
    mutationFn: () => api.updateProfile(form),
    onSuccess: () => {
      toast.success("Profile saved");
      qc.invalidateQueries({ queryKey: ["me"] });
      qc.invalidateQueries({ queryKey: ["users"] });
    },
  });
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  return (
    <Card>
      <CardHeader icon={<UserRound />} title="Profile" description="How you appear to the people on your requests." />
      <form onSubmit={onSubmit} className="grid gap-3 p-4 sm:grid-cols-2">
        <div>
          <Label htmlFor="p-email">Email</Label>
          <Input id="p-email" value={me?.email ?? ""} readOnly disabled aria-describedby="p-fixed" className="w-full" />
        </div>
        <div>
          <Label htmlFor="p-role">Role</Label>
          <Input id="p-role" value={me ? ROLE_LABEL[me.role] : ""} readOnly disabled aria-describedby="p-fixed" className="w-full" />
        </div>
        <p id="p-fixed" className="-mt-1 text-xs text-fg-subtle sm:col-span-2">Your email is your sign-in name and cannot be changed here. An administrator sets your role.</p>
        <div className="sm:col-span-2">
          <Label htmlFor="p-name">Full name</Label>
          <Input id="p-name" autoComplete="name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="w-full" />
        </div>
        <div>
          <Label htmlFor="p-title">Job title</Label>
          <Input id="p-title" value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} className="w-full" />
        </div>
        <div>
          <Label htmlFor="p-department">Department</Label>
          <Input id="p-department" value={form.department} onChange={(e) => setForm({ ...form, department: e.target.value })} className="w-full" />
        </div>
        {save.error && <p role="alert" className="text-sm text-danger sm:col-span-2">{save.error.message}</p>}
        <div className="sm:col-span-2"><Button type="submit" variant="primary" loading={save.isPending}>Save profile</Button></div>
      </form>
    </Card>
  );
}

function Password() {
  const { authConfig } = useSession();
  const [form, setForm] = useState({ current: "", next: "" });
  const change = useMutation({
    mutationFn: () => api.changePassword(form.current, form.next),
    onSuccess: () => {
      toast.success("Password changed. Other browsers have been signed out.");
      setForm({ current: "", next: "" });
    },
  });
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    change.mutate();
  };
  return (
    <Card>
      <CardHeader icon={<KeyRound />} title="Password" description="Changing it signs you out everywhere else." />
      <form onSubmit={onSubmit} className="grid gap-3 p-4 sm:grid-cols-2">
        <div>
          <Label htmlFor="pw-current">Current password</Label>
          <Input id="pw-current" type="password" autoComplete="current-password" value={form.current}
            onChange={(e) => setForm({ ...form, current: e.target.value })} className="w-full" />
        </div>
        <div>
          <Label htmlFor="pw-new">New password (at least {authConfig?.password_min ?? 10} characters)</Label>
          <Input id="pw-new" type="password" autoComplete="new-password" value={form.next}
            onChange={(e) => setForm({ ...form, next: e.target.value })} className="w-full" />
        </div>
        {change.error && <p role="alert" className="text-sm text-danger sm:col-span-2">{change.error.message}</p>}
        <div className="sm:col-span-2"><Button type="submit" loading={change.isPending}>Change password</Button></div>
      </form>
    </Card>
  );
}

export default function Account() {
  useDocumentTitle("Account");
  const { me, isPersona } = useSession();
  return (
    <>
      <PageHeader title="Account" />
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[760px] space-y-4 px-4 py-6 md:px-6">
          <div className="flex items-center gap-4">
            <Avatar name={me?.name} id={me?.id} size={48} />
            <div className="min-w-0">
            <h1 className="text-xl font-semibold tracking-[-0.02em]">{me?.name}</h1>
            <div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-fg-muted">
              {me && <Badge>{ROLE_LABEL[me.role]}</Badge>}
              {me?.department && <span>{me.department}</span>}
              {isPersona && <Badge tone="violet">Guest</Badge>}
              {me?.created_at && <span>Member since {absoluteTime(me.created_at)}</span>}
            </div>
            </div>
          </div>
          {isPersona ? (
            <EmptyState icon={<UserRound />} title="This is a demo persona"
              description="Demo personas have no account settings. Sign out and create an account to keep your own profile and requests." />
          ) : (
            <>
              <Profile />
              <Password />
            </>
          )}
        </div>
      </div>
    </>
  );
}
