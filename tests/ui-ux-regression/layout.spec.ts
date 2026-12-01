import { test } from "@playwright/test";

import {
  expectNoHorizontalOverflow,
  expectVisibleTargets,
  goToRoute,
  openGovernor,
  routes,
  type Theme,
} from "./helpers";

const themes: Theme[] = ["light", "dark"];
const viewports = [
  { name: "mobile", width: 360, height: 800, mobile: true },
  { name: "tablet", width: 768, height: 1024, mobile: false },
  { name: "desktop", width: 1440, height: 900, mobile: false },
] as const;

test.describe("responsive layout and target guards", () => {
  for (const theme of themes) {
    for (const viewport of viewports) {
      test(`${theme}/${viewport.name} has no overflow and usable targets`, async ({
        page,
      }) => {
        test.setTimeout(60_000);
        await page.setViewportSize({
          width: viewport.width,
          height: viewport.height,
        });
        await openGovernor(page, theme);

        for (const route of routes) {
          await goToRoute(page, route);
          await expectNoHorizontalOverflow(page);
          await expectVisibleTargets(page, viewport.mobile);
        }
      });
    }
  }
});
