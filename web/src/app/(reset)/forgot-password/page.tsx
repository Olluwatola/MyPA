"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { CircleAlertIcon, Loader2Icon } from "lucide-react";
import Link from "next/link";
import { useForm } from "react-hook-form";
import type { z } from "zod";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Form, FormControl, FormField, FormItem, FormLabel, FormMessage } from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api/client";
import { errorMessage, unwrap } from "@/lib/api/errors";
import { forgotPasswordSchema } from "@/lib/auth/form-schemas";

export default function ForgotPasswordPage() {
  const form = useForm<z.input<typeof forgotPasswordSchema>, unknown, z.output<typeof forgotPasswordSchema>>({
    resolver: zodResolver(forgotPasswordSchema),
    defaultValues: { email: "" },
  });

  const onSubmit = form.handleSubmit(async (body) => {
    try {
      unwrap(await api.POST("/api/v1/password-reset/request", { body }));
    } catch (error) {
      form.setError("root", { message: errorMessage(error) });
    }
  });

  const sent = form.formState.isSubmitSuccessful && !form.formState.errors.root;
  const rootError = form.formState.errors.root?.message;

  return (
    <Card className="gap-5 px-6">
      <h1 className="font-serif text-title font-medium">Reset your password</h1>
      <CardContent className="flex flex-col gap-5 px-0">
        {sent ? (
          <p role="status" className="text-sm text-ink-2">
            If that email has an account, we sent a message. The link in it works for 30 minutes.
          </p>
        ) : (
          <Form {...form}>
            <form onSubmit={onSubmit} noValidate className="flex flex-col gap-4">
              <FormField
                control={form.control}
                name="email"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>Email</FormLabel>
                    <FormControl>
                      <Input type="email" autoComplete="email" {...field} />
                    </FormControl>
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
                Send the link
              </Button>
            </form>
          </Form>
        )}
        <p className="text-center text-sm text-ink-2">
          <Link href="/login" className="font-medium text-accent underline">
            Back to sign in
          </Link>
        </p>
      </CardContent>
    </Card>
  );
}
