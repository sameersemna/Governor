import { expect, test } from "@playwright/test";

import { goToRoute, openGovernor } from "./helpers";

test.describe("resilience and destructive action states", () => {
  test("chat slow response exposes busy state and failed 500 preserves draft with alert", async ({
    page,
  }) => {
    await openGovernor(page, "dark");
    await goToRoute(page, { tab: "Chat", heading: "Chat test console" });

    await page
      .getByRole("combobox", { name: "Governor model" })
      .selectOption("coder");
    const prompt = page.getByRole("textbox", { name: "Chat prompt" });
    const send = page.getByRole("button", { name: "Send" });
    await prompt.fill("Preserve this draft after failure");

    const before = await send.boundingBox();
    await page.route("**/v1/chat/completions", async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 800));
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({
          error: { message: "forced browser failure" },
        }),
      });
    });

    await send.click();
    await expect(send).toBeDisabled();
    await expect(send).toHaveAttribute("aria-busy", "true");
    await expect(send).toContainText("Sending");

    await expect(send).toBeEnabled({ timeout: 5_000 });
    await expect(prompt).toHaveValue("Preserve this draft after failure");
    await expect(
      page
        .getByRole("alert")
        .filter({ hasText: "forced browser failure" }),
    ).toBeVisible();

    const after = await send.boundingBox();
    expect(after).not.toBeNull();
    expect(before).not.toBeNull();
    if (before && after) {
      expect(Math.abs(after.width - before.width)).toBeLessThanOrEqual(1);
      expect(Math.abs(after.height - before.height)).toBeLessThanOrEqual(1);
    }
  });

  test("empty chat prompt and invalid System One JSON expose alerts", async ({
    page,
  }) => {
    await openGovernor(page, "light");
    await goToRoute(page, { tab: "Chat", heading: "Chat test console" });

    await page.getByRole("button", { name: "Send" }).click();
    await expect(page.getByRole("alert", { name: "" }).first()).toBeVisible();
    await expect(
      page.getByRole("textbox", { name: "Chat prompt" }),
    ).toHaveAttribute("aria-invalid", "true");

    await page
      .getByRole("combobox", { name: "Governor model" })
      .selectOption("systemone");
    const questions = page.getByRole("textbox", {
      name: "System One questions JSON",
    });
    await questions.fill("{bad");
    await page.getByRole("textbox", { name: "Chat prompt" }).fill("test");
    await page.getByRole("button", { name: "Send" }).click();
    await expect(
      page
        .getByRole("alert")
        .filter({ hasText: "valid JSON" }),
    ).toBeVisible();
    await expect(questions).toHaveAttribute("aria-invalid", "true");
  });

  test("dismissed Ban confirmation performs no mutation", async ({ page }) => {
    await openGovernor(page, "light");
    await goToRoute(page, { tab: "Models", heading: "Model pool" });
    await expect
      .poll(async () =>
        page.getByRole("button", { name: /^Ban / }).count(),
      )
      .toBeGreaterThan(0);

    const ban = page.getByRole("button", { name: /^Ban / }).first();
    page.once("dialog", async (dialog) => {
      expect(dialog.message()).toContain("Ban");
      await dialog.dismiss();
    });
    await ban.click();
    await expect(ban).toBeEnabled();
  });
});
