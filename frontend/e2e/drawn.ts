import { expect, type Page } from "@playwright/test";

/** Waits until the sculpture at the top of a page has been printed. */
export async function drawn(page: Page) {
  await expect
    .poll(() =>
      page.locator(".plate canvas").evaluate((canvas: HTMLCanvasElement) =>
        canvas
          .getContext("2d")!
          .getImageData(0, 0, canvas.width, canvas.height)
          .data.some((value, i) => i % 4 === 3 && value > 200),
      ),
    )
    .toBe(true);
}
