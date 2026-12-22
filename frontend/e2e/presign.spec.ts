import { expect, test } from "@playwright/test";
import mismatch from "./fixtures/presign-mismatch.json" with { type: "json" };

test("an example runs the check and shows the verdict, reasons and evidence", async ({
  page,
}) => {
  let sent: Record<string, unknown> | null = null;
  await page.route("**/api/v1/presign", async (route) => {
    sent = route.request().postDataJSON();
    await route.fulfill({ json: mismatch });
  });
  await page.goto("/check");
  await expect(
    page.getByRole("heading", { name: "Check before you sign." }),
  ).toBeVisible();
  await page
    .getByRole("button", { name: /Pays someone other than you asked/ })
    .click();
  const result = page.getByRole("region", { name: "Result" });
  await expect(result.getByText("Block", { exact: true })).toBeVisible();
  await expect(result.getByText("REQUEST_OTHER_RECIPIENT")).toBeVisible();
  await expect(result.getByText(/Your request was read as/)).toBeVisible();
  expect(sent).toMatchObject({
    kind: "transaction",
    user_request: expect.stringContaining("send 50 USDC"),
  });
  // The example fills the form, so it can be edited and re-run.
  await expect(page.getByLabel("What did you ask for?")).toHaveValue(
    /send 50 USDC/,
  );
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({
    path: "../docs/screenshots/presign-check.png",
    animations: "disabled",
  });
  await result.getByText(/Evidence \(/).click();
  await expect(
    result.getByText("The unsigned payload as submitted"),
  ).toBeVisible();
});

test("invalid input is explained before anything is sent", async ({ page }) => {
  let posts = 0;
  await page.route("**/api/v1/presign", (route) => {
    posts++;
    return route.fulfill({ json: mismatch });
  });
  await page.goto("/check");
  await page.getByLabel("From (signer)").fill("0x123");
  await page.getByRole("button", { name: "Check payload" }).click();
  await expect(page.getByRole("alert")).toHaveText(/40-digit addresses/);
  await page.getByText("Typed data", { exact: true }).click();
  await page.getByLabel("Signer").fill("0x" + "a".repeat(40));
  await page.getByLabel("Typed data (JSON)").fill("{not json");
  await page.getByRole("button", { name: "Check payload" }).click();
  await expect(page.getByRole("alert")).toHaveText(/not valid JSON/);
  expect(posts).toBe(0);
});

test("the page fits a phone and the header links to it", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByRole("link", { name: "Pre-sign check" }).first().click();
  await expect(page).toHaveURL(/\/check$/);
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
});
