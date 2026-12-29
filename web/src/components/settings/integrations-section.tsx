"use client";

import { CalendarDaysIcon, FileTextIcon, Loader2Icon, MailIcon, SendIcon } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import {
  useConnect,
  useDisconnectGoogle,
  useDisconnectNotion,
  useIntegrationStatus,
  useNotificationSettings,
  useUnlinkTelegram,
} from "@/lib/settings/queries";
import { DisconnectButton } from "./disconnect-button";
import { InlineError } from "./inline-error";
import { SettingsRowsSkeleton, SettingsSection, StatusDot } from "./section";
import { TelegramConnect } from "./telegram-connect";

function IntegrationRow({
  icon: Icon,
  name,
  status,
  action,
  children,
}: {
  icon: LucideIcon;
  name: string;
  status: ReactNode;
  action: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div role="group" aria-label={name} className="flex flex-col gap-3 border-b border-border py-3 last:border-b-0">
      <div className="flex items-center justify-between gap-4">
        <div className="flex min-w-0 items-center gap-3">
          <span className="flex size-9 shrink-0 items-center justify-center rounded-md bg-sunken text-ink-2">
            <Icon aria-hidden className="size-4" />
          </span>
          <div className="flex min-w-0 flex-col">
            <span className="text-sm font-medium text-ink">{name}</span>
            <span className="flex items-center gap-1.5 text-sm text-ink-2">{status}</span>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">{action}</div>
      </div>
      {children}
    </div>
  );
}

function ConnectedStatus({ label }: { label: string }) {
  return (
    <>
      <StatusDot tone="success" />
      {label}
    </>
  );
}

function NotConnectedStatus() {
  return (
    <>
      <StatusDot tone="muted" />
      Not connected
    </>
  );
}

function ReconnectStatus() {
  return (
    <>
      <StatusDot tone="warning" />
      <span className="text-warning">Reconnect required</span>
    </>
  );
}

function ConnectButton({ label, onClick, pending }: { label: string; onClick: () => void; pending: boolean }) {
  return (
    <Button size="sm" onClick={onClick} disabled={pending}>
      {pending && <Loader2Icon aria-hidden className="animate-spin" />}
      {label}
    </Button>
  );
}

export function IntegrationsSection() {
  const status = useIntegrationStatus();
  const notifications = useNotificationSettings();
  const google = useConnect("google");
  const notion = useConnect("notion");
  const disconnectGoogle = useDisconnectGoogle();
  const disconnectNotion = useDisconnectNotion();
  const unlinkTelegram = useUnlinkTelegram();
  const [showTelegram, setShowTelegram] = useState(false);

  let body: ReactNode;
  if (status.isPending) {
    body = <SettingsRowsSkeleton rows={4} />;
  } else if (status.isError) {
    body = (
      <div className="flex flex-col items-start gap-3">
        <InlineError>Couldn&apos;t load your integrations. Check your connection and try again.</InlineError>
        <Button variant="outline" size="sm" onClick={() => status.refetch()}>
          Try again
        </Button>
      </div>
    );
  } else {
    const { email, calendar, telegram, notion: notionStatus } = status.data;
    // The only connection-health signal in the system is Telegram's (integration_status has none
    // yet — backend note). It drives both this row's badge and the notifications warning.
    const telegramUnhealthy = telegram.connected && notifications.data?.telegram_health?.healthy === false;

    body = (
      <div className="flex flex-col">
        <IntegrationRow
          icon={MailIcon}
          name="Email"
          status={
            email.connected ? (
              email.needs_reconnect ? (
                <ReconnectStatus />
              ) : (
                <ConnectedStatus label={email.account ?? "Connected"} />
              )
            ) : (
              <NotConnectedStatus />
            )
          }
          action={
            email.connected ? (
              <>
                {email.needs_reconnect && (
                  <ConnectButton label="Reconnect" onClick={google.connect} pending={google.pending} />
                )}
                <DisconnectButton
                  label="Disconnect"
                  title="Disconnect email?"
                  description="MyPA will stop reading your email. Your tasks and goals stay. You can reconnect any time."
                  confirmLabel="Disconnect email"
                  pending={disconnectGoogle.isPending}
                  onConfirm={() => disconnectGoogle.mutate("email")}
                />
              </>
            ) : (
              <ConnectButton label="Connect" onClick={google.connect} pending={google.pending} />
            )
          }
        />

        <IntegrationRow
          icon={CalendarDaysIcon}
          name="Calendar"
          status={
            calendar.connected ? (
              calendar.needs_reconnect ? (
                <ReconnectStatus />
              ) : (
                <ConnectedStatus label="Connected" />
              )
            ) : (
              <NotConnectedStatus />
            )
          }
          action={
            calendar.connected ? (
              <>
                {calendar.needs_reconnect && (
                  <ConnectButton label="Reconnect" onClick={google.connect} pending={google.pending} />
                )}
                <DisconnectButton
                  label="Disconnect"
                  title="Disconnect calendar?"
                  description="MyPA will stop reading your calendar. You can reconnect any time."
                  confirmLabel="Disconnect calendar"
                  pending={disconnectGoogle.isPending}
                  onConfirm={() => disconnectGoogle.mutate("calendar")}
                />
              </>
            ) : (
              <ConnectButton label="Connect" onClick={google.connect} pending={google.pending} />
            )
          }
        >
          {google.error && <InlineError>{google.error}</InlineError>}
        </IntegrationRow>

        <IntegrationRow
          icon={SendIcon}
          name="Telegram"
          status={
            telegramUnhealthy ? (
              <ReconnectStatus />
            ) : telegram.connected ? (
              <ConnectedStatus label="Connected" />
            ) : (
              <NotConnectedStatus />
            )
          }
          action={
            telegram.connected ? (
              <>
                {telegramUnhealthy && (
                  <Button
                    size="sm"
                    variant={showTelegram ? "ghost" : "default"}
                    onClick={() => setShowTelegram(!showTelegram)}
                  >
                    {showTelegram ? "Close" : "Reconnect"}
                  </Button>
                )}
                <DisconnectButton
                  label="Unlink"
                  title="Unlink Telegram?"
                  description="MyPA will stop sending to Telegram. In-app messages keep working. You can link it again any time."
                  confirmLabel="Unlink Telegram"
                  pending={unlinkTelegram.isPending}
                  onConfirm={() => unlinkTelegram.mutate()}
                />
              </>
            ) : showTelegram ? (
              <Button variant="ghost" size="sm" onClick={() => setShowTelegram(false)}>
                Cancel
              </Button>
            ) : (
              <ConnectButton label="Connect" onClick={() => setShowTelegram(true)} pending={false} />
            )
          }
        >
          {(!telegram.connected || telegramUnhealthy) && showTelegram && (
            <TelegramConnect onLinked={() => setShowTelegram(false)} />
          )}
        </IntegrationRow>

        <IntegrationRow
          icon={FileTextIcon}
          name="Notion"
          status={
            notionStatus.connected ? (
              notionStatus.needs_reconnect ? (
                <ReconnectStatus />
              ) : (
                <ConnectedStatus label={notionStatus.workspace_name ?? "Connected"} />
              )
            ) : (
              <NotConnectedStatus />
            )
          }
          action={
            notionStatus.connected ? (
              <>
                {notionStatus.needs_reconnect && (
                  <ConnectButton label="Reconnect" onClick={notion.connect} pending={notion.pending} />
                )}
                <DisconnectButton
                  label="Disconnect"
                  title="Disconnect Notion?"
                  description="MyPA will stop reading your Notion pages. You can reconnect any time."
                  confirmLabel="Disconnect Notion"
                  pending={disconnectNotion.isPending}
                  onConfirm={() => disconnectNotion.mutate()}
                />
              </>
            ) : (
              <ConnectButton label="Connect" onClick={notion.connect} pending={notion.pending} />
            )
          }
        >
          {notionStatus.connected && (
            <p className="text-sm text-ink-2">
              {notionStatus.shared_page_count > 0
                ? `MyPA can read ${notionStatus.shared_page_count} ${
                    notionStatus.shared_page_count === 1 ? "page" : "pages"
                  } — the ones you shared and the pages inside them. To change this, share or unshare pages in Notion.`
                : "MyPA can't read any pages yet. Share pages with MyPA in Notion to bring them in."}
            </p>
          )}
          {notion.error && <InlineError>{notion.error}</InlineError>}
        </IntegrationRow>
      </div>
    );
  }

  return (
    <SettingsSection id="integrations" title="Connections" description="Connect the accounts MyPA watches for you.">
      {body}
    </SettingsSection>
  );
}
