"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { CircleAlertIcon, Loader2Icon } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { useForm } from "react-hook-form";
import type { z } from "zod";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Form,
  FormControl,
  FormDescription,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api/client";
import { ApiError, errorMessage, unwrap } from "@/lib/api/errors";
import { resetPasswordSchema } from "@/lib/auth/form-schemas";
import { useAuth } from "@/lib/auth/use-session";

export default function ResetPasswordPage() {
  const { session, logout } = useAuth();
  const [outcome, setOutcome] = useState<"form" | "done" | "expired">("form");
  const form = useForm<z.input<typeof resetPasswordSchema>, unknown, z.output<typeof resetPasswordSchema>>({
    resolver: zodResolver(resetPasswordSchema),
    defaultValues: { password: "" },
  });

  const onSubmit = form.handleSubmit(async ({ password }) => {
    // The token sits after "#", so it never reaches a server log or a referrer.
    const token = new URLSearchParams(window.location.hash.slice(1)).get("token") ?? "";
    try {
      unwrap(await api.POST("/api/v1/password-reset/confirm", { body: { token, new_password: password } }));
    } catch (error) {
      if (error instanceof ApiError && error.status === 400) setOutcome("expired");
      else form.setError("root", { message: errorMessage(error) });
      return;
    }
    // The server has already refused this browser's old session; drop it here too.
    if (session.status === "authenticated") await logout();
    setOutcome("done");
  });

  const rootError = form.formState.errors.root?.message;

  return (
    <Card className="gap-5 px-6">
      <h1 className="font-serif text-title font-medium">Set a new password</h1>
      <CardContent className="flex flex-col gap-5 px-0">
        {outcome === "expired" && (
          <>
            <p role="alert" className="text-sm text-ink-2">
              This link has expired or was already used.
            </p>
            <Button asChild>
              <Link href="/forgot-password">Send a new one</Link>
            </Button>
          </>
        )}
        {outcome === "done" && (
          <>
            <p role="status" className="text-sm text-ink-2">
              Your password is changed, and every device is signed out.
            </p>
            <Button asChild>
              <Link href="/login">Sign in</Link>
            </Button>
          </>
        )}
        {outcome === "form" && (
          <Form {...form}>
            <form onSubmit={onSubmit} noValidate className="flex flex-col gap-4">
              <FormField
                control={form.control}
                name="password"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>New password</FormLabel>
                    <FormControl>
                      <Input type="password" autoComplete="new-password" {...field} />
                    </FormControl>
                    <FormDescription>At least 8 characters.</FormDescription>
                    <FormMessage />
                  </FormItem>
                )}
              />
              {rootError && (
                <p role="alert" className="flex items-center gap-1.5 text-sm text-danger">
                  <CircleAlertIcon aria-hidden className="size-4 shrink-0" />
                  {rootError}
                </p>
              )}
              <Button type="submit" disabled={form.formState.isSubmitting}>
                {form.formState.isSubmitting && <Loader2Icon aria-hidden className="animate-spin" />}
                Change password
              </Button>
            </form>
          </Form>
        )}
      </CardContent>
    </Card>
  );
}
