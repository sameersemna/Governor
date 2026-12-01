import { expect, test } from "@playwright/test";

import {
  openGovernor,
  setTheme,
  THEME_STORAGE_KEY,
  type Theme,
} from "./helpers";

const themes: Theme[] = ["light", "dark"];

test.describe("theme persistence", () => {
  for (const theme of themes) {
    test(`${theme} theme persists across reload`, async ({ page }) => {
      await openGovernor(page, theme);
      await expect
        .poll(() =>
          page.evaluate(() => document.documentElement.dataset.theme),
        )
        .toBe(theme);
      await expect
        .poll(() =>
          page.evaluate((key) => localStorage.getItem(key), THEME_STORAGE_KEY),
        )
        .toBe(theme);

      await page.reload();
      await expect
        .poll(() =>
          page.evaluate(() => document.documentElement.dataset.theme),
        )
        .toBe(theme);
    });
  }

  test("toggle switches themes and dark primary containers avoid white glare", async ({
    page,
  }) => {
    await openGovernor(page, "light");
    await page
      .getByRole("button", { name: /Switch to dark theme/i })
      .click();
    await expect
      .poll(() =>
        page.evaluate(() => document.documentElement.dataset.theme),
      )
      .toBe("dark");

    await page.reload();
    await expect
      .poll(() =>
        page.evaluate(() => document.documentElement.dataset.theme),
      )
      .toBe("dark");

    const glare = await page.evaluate(() => {
      const glareElements: Array<{
        tag: string;
        label: string | null;
        backgroundColor: string;
        backgroundImage: string;
      }> = [];
      const selectors =
        ".sidebar, .card, .chat-panel, .chat-meta, .detail-drawer";
      for (const element of Array.from(
        document.querySelectorAll<HTMLElement>(selectors),
      )) {
        if (element.offsetParent === null) continue;
        const style = getComputedStyle(element);
        const values = [style.backgroundColor, style.backgroundImage];
        if (
          values.some((value) =>
            /rgb\(255,\s*255,\s*255\)|#fff(?:fff)?/i.test(value),
          )
        ) {
          glareElements.push({
            tag: element.tagName,
            label:
              element.getAttribute("aria-label") ||
              element.textContent?.trim().slice(0, 60) ||
              null,
            backgroundColor: style.backgroundColor,
            backgroundImage: style.backgroundImage,
          });
        }
      }
      return glareElements;
    });

    expect(glare, `dark-mode white glare detected: ${JSON.stringify(glare)}`).toEqual([]);

    await setTheme(page, "light");
    await expect
      .poll(() =>
        page.evaluate(() => document.documentElement.dataset.theme),
      )
      .toBe("light");
  });
});
