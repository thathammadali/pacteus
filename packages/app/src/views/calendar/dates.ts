export type CalendarViewType = "dayGridMonth" | "timeGridWeek" | "timeGridDay" | "listWeek";

export const DAY_MS = 86_400_000;

export function startOfDay(d: Date): Date {
  const x = new Date(d);
  x.setHours(0, 0, 0, 0);
  return x;
}

export function addDays(d: Date, n: number): Date {
  const x = new Date(d);
  x.setDate(x.getDate() + n);
  return x;
}

/** Weeks start on Sunday, matching the previous FullCalendar default. */
export function startOfWeek(d: Date): Date {
  const x = startOfDay(d);
  x.setDate(x.getDate() - x.getDay());
  return x;
}

export function isSameDay(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

export function rangeFor(view: CalendarViewType, cursor: Date): { start: Date; end: Date } {
  switch (view) {
    case "timeGridDay": {
      const s = startOfDay(cursor);
      return { start: s, end: addDays(s, 1) };
    }
    case "dayGridMonth": {
      const first = new Date(cursor.getFullYear(), cursor.getMonth(), 1);
      const s = startOfWeek(first);
      return { start: s, end: addDays(s, 42) };
    }
    default: {
      const s = startOfWeek(cursor);
      return { start: s, end: addDays(s, 7) };
    }
  }
}

export function titleFor(view: CalendarViewType, cursor: Date): string {
  const month = (d: Date, long = true) => d.toLocaleDateString(undefined, { month: long ? "long" : "short" });
  if (view === "dayGridMonth") return `${month(cursor)} ${cursor.getFullYear()}`;
  if (view === "timeGridDay") {
    return cursor.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric", year: "numeric" });
  }
  const { start, end } = rangeFor(view, cursor);
  const last = addDays(end, -1);
  if (start.getMonth() === last.getMonth()) {
    return `${month(start)} ${start.getDate()} – ${last.getDate()}, ${last.getFullYear()}`;
  }
  return `${month(start, false)} ${start.getDate()} – ${month(last, false)} ${last.getDate()}, ${last.getFullYear()}`;
}

export function stepCursor(view: CalendarViewType, cursor: Date, dir: -1 | 1): Date {
  if (view === "dayGridMonth") return new Date(cursor.getFullYear(), cursor.getMonth() + dir, 1);
  if (view === "timeGridDay") return addDays(cursor, dir);
  return addDays(cursor, 7 * dir);
}

export function formatTime(d: Date): string {
  return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}
