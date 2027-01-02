import { expect, test } from "@playwright/test";

test("connects to FastAPI and navigates documentation", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/");
  await expect(page.getByText("Live analysis ready")).toBeVisible();
  await page
    .getByRole("navigation", { name: "Main navigation" })
    .getByRole("link", { name: "Methodology" })
    .click();
  await expect(
    page.getByRole("heading", { name: "Evidence before interpretation." }),
  ).toBeVisible();
  await page.goto("/");
  await page.screenshot({
    path: "../.artifacts/foundation-desktop.png",
    fullPage: true,
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByText("Live analysis ready")).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: "../.artifacts/foundation-mobile.png",
    fullPage: true,
  });
  expect(errors).toEqual([]);
});

test("shows a real API failure and allows retry", async ({ page }) => {
  await page.route("**/api/v1/ready", (route) =>
    route.fulfill({ status: 503, body: "{}" }),
  );
  // The faked clock would otherwise draw two minutes of moving dots.
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.clock.install();
  await page.goto("/");
  await expect(page.getByText("Backend waking up…").first()).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Analyze transaction" }),
  ).toBeDisabled();
  for (let attempt = 0; attempt < 8; attempt++) {
    await page.clock.runFor(16000);
  }
  await expect(page.getByText("Recorded demo available")).toBeVisible();
  await page.unroute("**/api/v1/ready");
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(page.getByText("Live analysis ready")).toBeVisible();
});

const pages = [
  "/",
  "/check",
  "/methodology",
  "/architecture",
  "/docs",
  "/reports/saved-live",
  "/nope",
];
for (const [device, viewport] of [
  ["desktop", { width: 1440, height: 900 }],
  ["phone", { width: 390, height: 844 }],
] as const)
  test(`every header link works from every page on a ${device}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    for (const from of pages)
      for (const to of [
        "/check",
        "/methodology",
        "/architecture",
        "/docs",
        "/",
      ]) {
        if (from === to) continue;
        await page.goto(from);
        await page
          .locator(`.site-header a[href="${to}"]`)
          .click({ timeout: 3000 });
        await expect(page).toHaveURL(to);
      }
  });

test("the whole menu fits small phones", async ({ page }) => {
  await page.goto("/methodology");
  for (const width of [320, 344, 360, 375]) {
    await page.setViewportSize({ width, height: 740 });
    const right = await page
      .locator(".site-header nav a")
      .last()
      .evaluate((link) => link.getBoundingClientRect().right);
    expect(right).toBeLessThanOrEqual(width - 19);
  }
});

test("a link to the page you are on goes back to its top", async ({ page }) => {
  await page.goto("/methodology");
  await page.locator('.site-footer a[href="/methodology"]').click();
  await expect.poll(() => page.evaluate(() => scrollY)).toBe(0);
});

test("the list of approvals keeps one line each on a tablet", async ({
  page,
}) => {
  await page.setViewportSize({ width: 820, height: 1180 });
  await page.goto("/");
  const [height, spills] = await page
    .locator(".register")
    .evaluate((register) => {
      const links = [...register.querySelectorAll("li a")];
      const right = register.getBoundingClientRect().right;
      return [
        Math.max(...links.map((a) => a.getBoundingClientRect().height)),
        links.some((a) => a.getBoundingClientRect().right > right + 1),
      ];
    });
  expect(height).toBeLessThan(30);
  expect(spills).toBe(false);
});
