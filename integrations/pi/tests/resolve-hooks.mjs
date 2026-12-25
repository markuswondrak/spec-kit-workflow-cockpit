const PI_PACKAGES = new Set([
  "@earendil-works/pi-coding-agent",
  "@earendil-works/pi-tui",
  "typebox",
]);

const PI_PACKAGE_ROOT = new URL("../package.json", import.meta.url).href;

function isPiPackage(specifier) {
  if (PI_PACKAGES.has(specifier)) return true;
  for (const pkg of PI_PACKAGES) {
    if (specifier.startsWith(`${pkg}/`)) return true;
  }
  return false;
}

export async function resolve(specifier, context, nextResolve) {
  if (isPiPackage(specifier)) {
    return nextResolve(specifier, { ...context, parentURL: PI_PACKAGE_ROOT });
  }
  return nextResolve(specifier, context);
}
