import { cn } from "@/lib/utils";
import { STEP_LABEL, STEPS, stepNumber, type Step } from "@/lib/onboarding/steps";

/** "Step 2 of 4" plus a 4-segment bar (design-system §7.5): done and current in accent, upcoming in border. */
export function StepIndicator({ step }: { step: Step }) {
  const current = stepNumber(step);
  return (
    <div role="group" aria-label={`Step ${current} of ${STEPS.length}: ${STEP_LABEL[step]}`} className="flex flex-col gap-2">
      <p aria-hidden className="text-sm text-ink-2 tabular-nums">
        Step {current} of {STEPS.length}
      </p>
      <ol aria-hidden className="grid grid-cols-4 gap-2">
        {STEPS.map((s, index) => (
          <li
            key={s}
            className={cn(
              "h-1.5 rounded-full",
              index + 1 < current && "bg-accent",
              index + 1 === current && "border border-accent bg-accent-soft",
              index + 1 > current && "bg-border",
            )}
          />
        ))}
      </ol>
    </div>
  );
}
