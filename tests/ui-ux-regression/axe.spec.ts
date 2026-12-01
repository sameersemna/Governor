import { expect, test } from "@playwright/test";

import {
  expectAxeClean,
  goToRoute,
  openGovernor,
  routes,
  type Theme,
} from "./helpers";

const themes: Theme[] = ["light", "dark"];

test.describe("Axe WCAG regression scans", () => {
  for (const theme of themes) {
    for (const route of routes) {
      test(`${theme}/${route.tab} primary route is axe-clean`, async ({
        page,
      }) => {
        await openGovernor(page, theme);
        await goToRoute(page, route);
        await expectAxeClean(
          page,
          `${theme} theme / ${route.tab} route`,
        );
      });
    }

    test(`${theme}/Models model drawer is axe-clean`, async ({ page }) => {
      await openGovernor(page, theme);
      await goToRoute(page, { tab: "Models", heading: "Model pool" });
      await page
        .getByRole("button", { name: /Open details for/i })
        .first()
        .click();
      await expectAxeClean(
        page,
        `${theme} theme / model details drawer`,
      );
      await page.keyboard.press("Escape");
    });

    test(`${theme}/overview telemetry window dropdown state is axe-clean`, async ({
      page,
    }) => {
      test.setTimeout(45_000);
      await openGovernor(page, theme);
      const timeWindow = page.getByRole("combobox", {
        name: "Telemetry time window",
      });
      await expect(timeWindow).toBeVisible({ timeout: 20_000 });
      await timeWindow.focus({ timeout: 10_000 });
      await timeWindow.press("Alt+ArrowDown");
      await expectAxeClean(
        page,
        `${theme} theme / telemetry window dropdown`,
      );
    });
  }
});
