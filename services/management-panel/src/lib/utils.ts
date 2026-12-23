type ClassValue = string | number | null | undefined | false | ClassValue[] | Record<string, unknown>;

// Replaces clsx + tailwind-merge: joins truthy class names and lets a later
// utility win over an earlier one from the same Tailwind group prefix.
export function cn(...inputs: ClassValue[]): string {
  const flat: string[] = [];
  const walk = (value: ClassValue): void => {
    if (!value) return;
    if (typeof value === 'string' || typeof value === 'number') {
      flat.push(...String(value).split(/\s+/).filter(Boolean));
    } else if (Array.isArray(value)) {
      value.forEach(walk);
    } else {
      for (const [key, on] of Object.entries(value)) if (on) flat.push(key);
    }
  };
  inputs.forEach(walk);
  const seen = new Map<string, number>();
  flat.forEach((cls, i) => {
    const group = cls.replace(/^-/, '').split('-')[0];
    seen.set(group, i);
  });
  return flat.filter((cls, i) => seen.get(cls.replace(/^-/, '').split('-')[0]) === i).join(' ');
}
