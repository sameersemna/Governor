import AxeBuilder from "@axe-core/playwright";
import { expect, Page } from "@playwright/test";

export type Theme = "light" | "dark";

export const THEME_STORAGE_KEY = "governor-theme";

export const routes = [
  { tab: "Overview", heading: "System overview" },
  { tab: "Models", heading: "Model pool" },
  { tab: "Routes", heading: "Route decisions" },
  { tab: "Requests", heading: "Request logs" },
  { tab: "Decisions", heading: "System One decisions" },
  { tab: "Chat", heading: "Chat test console" },
  { tab: "Metrics", heading: "Prometheus metrics" },
  { tab: "Settings", heading: "Runtime settings" },
] as const;

export async function openGovernor(page: Page, theme: Theme): Promise<void> {
  await page.goto("/governor/ui#overview");
  await page.evaluate(
    ([key, initialTheme]: [string, Theme]) => {
      localStorage.setItem(key, initialTheme);
    },
    [THEME_STORAGE_KEY, theme],
  );
  await page.reload();
  await expect
    .poll(() =>
      page.evaluate(() => document.documentElement.dataset.theme),
    )
    .toBe(theme);
  await expect(
    page.getByRole("heading", { name: "System overview", level: 1 }),
  ).toBeVisible({ timeout: 20_000 });
}

export async function setTheme(page: Page, theme: Theme): Promise<void> {
  await page.evaluate(
    ([key, nextTheme]: [string, Theme]) => {
      localStorage.setItem(key, nextTheme);
    },
    [THEME_STORAGE_KEY, theme],
  );
  await page.reload();
  await expect
    .poll(() =>
      page.evaluate(() => document.documentElement.dataset.theme),
    )
    .toBe(theme);
}

export async function goToRoute(
  page: Page,
  route: (typeof routes)[number],
): Promise<void> {
  const tab = page.getByRole("tab", { name: route.tab, exact: true });
  await expect(tab).toBeAttached({ timeout: 10_000 });
  await tab.click({ timeout: 10_000 });
  await expect(tab).toHaveAttribute("aria-selected", "true", {
    timeout: 10_000,
  });
  await expect(
    page.getByRole("tabpanel", { name: new RegExp(route.tab, "i") }),
  ).toBeVisible();
  await page.evaluate(() =>
    new Promise<void>((resolve) =>
      requestAnimationFrame(() =>
        requestAnimationFrame(() => resolve()),
      ),
    ),
  );
}

function formatAxeViolations(
  label: string,
  violations: Awaited<ReturnType<AxeBuilder["analyze"]>>["violations"],
): string {
  if (violations.length === 0) {
    return `${label}: no axe violations`;
  }
  return [
    `${label}: ${violations.length} axe violation(s)`,
    ...violations.map((violation) => {
      const nodes = violation.nodes
        .map(
          (node) =>
            `  - ${node.html}\n    target: ${node.target.join(", ")}\n    failure: ${node.failureSummary || "none"}`,
        )
        .join("\n");
      return `[${violation.impact || "unknown"}] ${violation.id}: ${violation.help}\n${nodes}`;
    }),
  ].join("\n");
}

export async function expectAxeClean(
  page: Page,
  label: string,
): Promise<void> {
  const standard = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();

  const enhanced = await new AxeBuilder({ page })
    .withRules(["color-contrast-enhanced"])
    .analyze();

  const violations = [
    ...standard.violations,
    ...enhanced.violations.filter(
      (violation) =>
        !standard.violations.some(
          (standardViolation) => standardViolation.id === violation.id,
        ),
    ),
  ];

  expect(violations, formatAxeViolations(label, violations)).toEqual([]);
}

export async function expectNoHorizontalOverflow(
  page: Page,
): Promise<void> {
  const dimensions = await page.evaluate(() => ({
    viewport: window.innerWidth,
    documentWidth: document.documentElement.scrollWidth,
  }));
  expect(
    dimensions.documentWidth,
    `horizontal overflow: document ${dimensions.documentWidth}px / viewport ${dimensions.viewport}px`,
  ).toBeLessThanOrEqual(dimensions.viewport);
}

export async function expectVisibleTargets(
  page: Page,
  mobile: boolean,
): Promise<void> {
  const undersized = await page.evaluate((isMobile) => {
    const candidates = Array.from(
      document.querySelectorAll<
        HTMLElement | HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement
      >(
        'button,a[href],input,select,textarea,label,[role="button"],[tabindex]:not([tabindex="-1"])',
      ),
    );
    return candidates
      .filter((element) => {
        if (
          element instanceof HTMLInputElement &&
          (element.type === "checkbox" || element.type === "radio")
        ) {
          return false;
        }
        if (
          element instanceof HTMLLabelElement &&
          element.classList.contains("sr-only")
        ) {
          return false;
        }
        const style = getComputedStyle(element);
        const rect = element.getBoundingClientRect();
        return (
          style.display !== "none" &&
          style.visibility !== "hidden" &&
          element.offsetParent !== null &&
          rect.width > 0 &&
          rect.height > 0 &&
          rect.bottom >= 0 &&
          rect.top <= window.innerHeight
        );
      })
      .filter((element) => {
        const rect = element.getBoundingClientRect();
        const minimum = isMobile ? 44 : 24;
        return rect.width < minimum || rect.height < minimum;
      })
      .map((element) => {
        const rect = element.getBoundingClientRect();
        const label =
          element.getAttribute("aria-label") ||
          element.textContent?.trim() ||
          element.tagName;
        return {
          label,
          tag: element.tagName,
          width: Math.round(rect.width * 10) / 10,
          height: Math.round(rect.height * 10) / 10,
        };
      });
  }, mobile);

  expect(
    undersized,
    `undersized visible controls (mobile=${mobile}): ${JSON.stringify(undersized)}`,
  ).toEqual([]);
}
