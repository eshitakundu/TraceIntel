import { expect, test, type Page } from "@playwright/test";
import { drawn } from "./drawn";

const picture = (page: Page) =>
  page
    .locator(".scene canvas")
    .evaluate((canvas: HTMLCanvasElement) => canvas.toDataURL());
const line = (page: Page) =>
  page
    .locator(".scene")
    .evaluate((scene: HTMLElement) =>
      parseFloat(scene.style.getPropertyValue("--pen")),
    );

test("the hand signs the payment you pick, and is stopped when it should be", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/");
  await expect.poll(() => line(page)).toBeGreaterThan(400);
  await page.waitForTimeout(2500);
  const stopped = await line(page);

  await page.getByRole("button", { name: /Pay the right person/ }).click();
  await expect(page.locator(".signing")).toHaveText("50 USDC to 0x1111…1111");
  await expect.poll(() => line(page)).toBeGreaterThan(stopped + 50);
  await expect(page.getByRole("status").first()).toHaveText(/^Allow\./);

  await page.getByRole("button", { name: /Pay a stranger/ }).click();
  await expect(page.locator(".signing")).toHaveText("50 USDC to 0x0000…beef");
  await expect(page.getByRole("status").first()).toHaveText(/^Block\./);
  await page.waitForTimeout(3500);
  expect(await line(page)).toBeCloseTo(stopped, 0);
  expect(errors).toEqual([]);
});

test("the dots drift, and hold still when paused or when motion is reduced", async ({
  page,
}) => {
  await page.goto("/");
  await page.waitForTimeout(7000);
  const first = await picture(page);
  await expect.poll(() => picture(page)).not.toBe(first);
  await page.getByRole("button", { name: "Pause motion" }).click();
  await page.waitForTimeout(400);
  const paused = await picture(page);
  await page.waitForTimeout(500);
  expect(await picture(page)).toBe(paused);

  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.reload();
  await page.waitForTimeout(1500);
  const calm = await picture(page);
  await page.waitForTimeout(500);
  expect(await picture(page)).toBe(calm);
  // Without motion the answer and the payment are simply there.
  await page.getByRole("button", { name: /Pay a stranger/ }).click();
  await expect(page.locator(".signing")).toHaveText("50 USDC to 0x0000…beef");
});

test("the hundred approvals are listed and can be picked out by verdict", async ({
  page,
}) => {
  await page.goto("/");
  const blocked = page.locator(".register li.block a");
  await expect(page.locator(".register li")).toHaveCount(100);
  await expect(blocked).toHaveCount(3);
  await expect(blocked.first()).toHaveAttribute(
    "href",
    /^https:\/\/etherscan\.io\/tx\/0x[0-9a-f]{64}$/,
  );
  const loud = await blocked
    .first()
    .evaluate((link) => getComputedStyle(link).fontWeight);
  await page.getByRole("button", { name: /35 allowed/ }).click();
  await expect(blocked.first()).not.toHaveCSS("font-weight", loud);
});

for (const path of [
  "/check",
  "/reports/saved-live",
  "/methodology",
  "/architecture",
  "/docs",
  "/nope",
])
  test(`${path} opens with its own picture`, async ({ page }) => {
    await page.goto(path);
    await expect(page.locator(".plate h1")).toBeVisible();
    await drawn(page);
  });
