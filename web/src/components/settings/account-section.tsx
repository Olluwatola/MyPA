"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { Loader2Icon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { ConfirmDialog } from "@/components/confirm-dialog";
import { LogoutButton } from "@/components/logout-button";
import { Button } from "@/components/ui/button";
import { Form, FormControl, FormField, FormItem, FormLabel, FormMessage } from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/use-session";
import {
  useBriefingSettings,
  useChangePassword,
  useDeleteAccount,
  useUpdateBriefingSettings,
} from "@/lib/settings/queries";
import { InlineError } from "./inline-error";
import { SettingsSection } from "./section";

const passwordSchema = z.object({
  current_password: z.string().min(1, "Enter your current password."),
  new_password: z.string().min(8, "Use at least 8 characters."),
});

/** Maps the password change's 401/400 to its own sentence; anything else is the generic fallback. */
function passwordError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "Current password is incorrect.";
    if (error.status === 400) return "Your password is managed by Google.";
  }
  return "Couldn't change your password. Try again.";
}

function ChangePasswordForm() {
  const changePassword = useChangePassword();
  const form = useForm<z.infer<typeof passwordSchema>>({
    resolver: zodResolver(passwordSchema),
    defaultValues: { current_password: "", new_password: "" },
  });

  const onSubmit = form.handleSubmit(async (values) => {
    try {
      await changePassword.mutateAsync(values);
      form.reset();
      toast.success("Password changed");
    } catch (error) {
      form.setError("root", { message: passwordError(error) });
    }
  });

  return (
    <Form {...form}>
      <form onSubmit={onSubmit} noValidate className="flex flex-col gap-4">
        <FormField
          control={form.control}
          name="current_password"
          render={({ field }) => (
            <FormItem>
              <FormLabel>Current password</FormLabel>
              <FormControl>
                <Input type="password" autoComplete="current-password" {...field} />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />
        <FormField
          control={form.control}
          name="new_password"
          render={({ field }) => (
            <FormItem>
              <FormLabel>New password</FormLabel>
              <FormControl>
                <Input type="password" autoComplete="new-password" {...field} />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />
        {form.formState.errors.root && <InlineError>{form.formState.errors.root.message}</InlineError>}
        <Button type="submit" className="self-start" disabled={form.formState.isSubmitting}>
          {form.formState.isSubmitting && <Loader2Icon aria-hidden className="animate-spin" />}
          Change password
        </Button>
      </form>
    </Form>
  );
}

/** Saved when the field loses focus. */
function Nicknames() {
  const settings = useBriefingSettings();
  const update = useUpdateBriefingSettings();
  if (!settings.data) return null;
  const saved = settings.data.nicknames ?? "";

  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor="nicknames">What people call you</Label>
      <Input
        id="nicknames"
        key={saved}
        defaultValue={saved}
        maxLength={100}
        placeholder="e.g. Tola, TJ"
        onBlur={(event) => {
          const value = event.target.value.trim();
          if (value !== saved) update.mutate({ nicknames: value }, { onSuccess: () => toast.success("Saved") });
        }}
      />
      <p className="text-sm text-ink-2">
        Separate names with commas. A request to any of them counts as a request to you.
      </p>
      {update.isError && <InlineError>Couldn&apos;t save that. Try again.</InlineError>}
    </div>
  );
}

function DeleteAccount() {
  const { logout } = useAuth();
  const router = useRouter();
  const deleteAccount = useDeleteAccount();
  const [open, setOpen] = useState(false);

  const confirm = async () => {
    await deleteAccount.mutateAsync();
    await logout(); // clears the in-memory token, cache and session
    router.replace("/login");
  };

  return (
    <>
      <Button
        variant="destructive"
        className="self-start"
        disabled={deleteAccount.isPending}
        onClick={() => setOpen(true)}
      >
        {deleteAccount.isPending && <Loader2Icon aria-hidden className="animate-spin" />}
        Delete account
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title="Delete your account?"
        description="This permanently deletes your account and everything MyPA has stored for you. It can't be undone."
        confirmLabel="Delete my account"
        onConfirm={confirm}
      />
    </>
  );
}

export function AccountSection() {
  const { session } = useAuth();
  const email = session.status === "authenticated" ? session.user.email : null;

  return (
    <SettingsSection id="account" title="Account">
      <div className="flex flex-col gap-6">
        <div className="flex flex-col gap-1">
          <span className="text-sm font-medium text-ink">Email</span>
          <span className="text-sm text-ink-2">{email}</span>
        </div>

        <Nicknames />

        <ChangePasswordForm />

        <div className="flex flex-col gap-3 border-t border-border pt-6">
          <LogoutButton />
          <div className="flex flex-col gap-1">
            <DeleteAccount />
            <p className="text-sm text-ink-2">Permanently removes your account and all stored data.</p>
          </div>
        </div>
      </div>
    </SettingsSection>
  );
}
