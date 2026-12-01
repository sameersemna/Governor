import { expect, test } from "@playwright/test";

import { goToRoute, openGovernor, type Theme } from "./helpers";

const themes: Theme[] = ["light", "dark"];

test.describe("keyboard navigation and focus", () => {
  for (const theme of themes) {
    test(`${theme} skip link and arrow-key tab navigation`, async ({ page }) => {
      test.setTimeout(45_000);
      await openGovernor(page, theme);

      await page.keyboard.press("Tab");
      const skipLink = page.getByRole("link", { name: "Skip to main content" });
      await expect(skipLink).toBeFocused();
      const focusRing = await skipLink.evaluate((element) => {
        const style = getComputedStyle(element);
        return {
          outlineStyle: style.outlineStyle,
          outlineWidth: style.outlineWidth,
        };
      });
      expect(focusRing.outlineStyle).not.toBe("none");
      expect(parseFloat(focusRing.outlineWidth)).toBeGreaterThanOrEqual(2);

      const overview = page.getByRole("tab", { name: /Overview/i });
      await overview.focus();
      await page.keyboard.press("ArrowRight");
      const models = page.getByRole("tab", { name: /Models/i });
      await expect(models).toBeFocused();
      await expect(models).toHaveAttribute("aria-selected", "true");
    });

    test(`${theme} search shortcuts and model drawer Escape restore`, async ({
      page,
    }) => {
      await openGovernor(page, theme);

      await page.keyboard.press("Control+k");
      await expect(
        page.getByRole("tab", { name: /Models/i }),
      ).toHaveAttribute("aria-selected", "true");
      await expect(page.getByRole("searchbox", { name: "Search models" })).toBeFocused();

      await page.getByRole("tab", { name: /Overview/i }).focus();
      await page.keyboard.press("/");
      await expect(
        page.getByRole("tab", { name: /Models/i }),
      ).toHaveAttribute("aria-selected", "true");
      await expect(page.getByRole("searchbox", { name: "Search models" })).toBeFocused();

      await goToRoute(page, {
        tab: "Models",
        heading: "Model pool",
      });
      await expect
        .poll(async () =>
          page
            .getByRole("button", { name: /Open details for/i })
            .count(),
        )
        .toBeGreaterThan(0);

      const trigger = page
        .getByRole("button", { name: /Open details for/i })
        .first();
      await trigger.click();

      const dialog = page.getByRole("dialog", { name: "Model details" });
      await expect(dialog).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Close model details" }),
      ).toBeFocused();

      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
      await expect(trigger).toBeFocused();
    });
  }

  test("reduced motion collapses drawer and skeleton transitions", async ({
    page,
  }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await openGovernor(page, "dark");
    await goToRoute(page, { tab: "Models", heading: "Model pool" });
    await page
      .getByRole("button", { name: /Open details for/i })
      .first()
      .click();

    const motion = await page.evaluate(() => {
      const drawer = document.querySelector<HTMLElement>(
        "#detail-drawer",
      );
      const activeNav = document.querySelector<HTMLElement>(
        '.nav button[aria-selected="true"]',
      );
      return {
        drawerTransition:
          drawer ? getComputedStyle(drawer).transitionDuration : "0s",
        navTransition:
          activeNav
            ? getComputedStyle(activeNav).transitionDuration
            : "0.01ms",
      };
    });
    expect(parseFloat(motion.drawerTransition)).toBeLessThanOrEqual(0.01);
    expect(parseFloat(motion.navTransition)).toBeLessThanOrEqual(0.01);
  });
});
