/** Dutch number formatting: decimal comma, fixed number of decimals. */
export function nl(value: number, decimals: number): string {
  return value.toLocaleString('nl-NL', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}
