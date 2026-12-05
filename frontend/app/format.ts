const integerFormatter = new Intl.NumberFormat("en-IN");
const dateFormatter = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeZone: "Asia/Kolkata" });
const dateTimeFormatter = new Intl.DateTimeFormat("en-IN", {
  dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kolkata",
});

const timeFormatter = new Intl.DateTimeFormat("en-IN", { timeStyle: "short", timeZone: "Asia/Kolkata" });
export const formatTime = (value: string) => `${timeFormatter.format(new Date(value))} IST`;

export const formatDate = (value: string) => dateFormatter.format(new Date(value));
export const formatDateTime = (value: string) => `${dateTimeFormatter.format(new Date(value))} IST`;

export function formatMoney(paise: number | null) {
  if (paise === null || !Number.isSafeInteger(paise) || paise < 0) return "Unavailable";
  const amount = BigInt(paise);
  return `₹${integerFormatter.format(amount / 100n)}.${(amount % 100n).toString().padStart(2, "0")}`;
}

export function editableMoney(paise: number | null) {
  return paise === null ? "" : `${Math.floor(paise / 100)}.${(paise % 100).toString().padStart(2, "0")}`;
}

export function parseRupees(input: string) {
  const normalized = input.trim();
  if (!normalized) return null;
  if (!/^\d{1,14}(\.\d{1,2})?$/.test(normalized)) throw new Error("Use rupees with up to two decimal places.");
  const [rupees, fraction = ""] = normalized.split(".");
  const paise = BigInt(rupees) * 100n + BigInt(fraction.padEnd(2, "0"));
  if (paise > BigInt(Number.MAX_SAFE_INTEGER)) throw new Error("The amount is too large.");
  return Number(paise);
}

export function label(value: string) {
  return value.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());
}

export function referenceSuffix(value: string) {
  return (value.split(":").at(-1) ?? value).slice(-6).toUpperCase();
}
