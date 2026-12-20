import React, { useEffect, useMemo, useRef, useState } from "react";
import { Pressable as RNPressable, ScrollView as RNScrollView, View as RNView, type LayoutChangeEvent } from "react-native";
import { ScrollView, Text, View } from "../../ui";
import { addDays, formatTime, isSameDay, rangeFor, startOfDay, type CalendarViewType } from "./dates";

export interface CalEvent<P = unknown> {
  id: string;
  title: string;
  start: Date;
  end: Date;
  bg: string;
  border: string;
  text: string;
  done?: boolean;
  payload: P;
}

interface Props<P> {
  view: CalendarViewType;
  cursor: Date;
  events: CalEvent<P>[];
  onEventPress: (ev: CalEvent<P>) => void;
  /** Tap on an empty slot (month: the day at 09:00, week/day: the tapped half hour). */
  onSlotPress: (start: Date, end: Date) => void;
  onPickDay: (day: Date) => void;
}

const HOUR_PX = 52;
const GUTTER = 52;
const MIN_DAY_WIDTH = 92;

function layoutDay<P>(events: CalEvent<P>[]): { ev: CalEvent<P>; col: number; cols: number }[] {
  const sorted = [...events].sort((a, b) => a.start.getTime() - b.start.getTime() || b.end.getTime() - a.end.getTime());
  const placed: { ev: CalEvent<P>; col: number; cols: number }[] = [];
  let cluster: typeof placed = [];
  let clusterEnd = 0;
  const flush = () => {
    const cols = Math.max(1, ...cluster.map((c) => c.col + 1));
    cluster.forEach((c) => (c.cols = cols));
    placed.push(...cluster);
    cluster = [];
  };
  for (const ev of sorted) {
    if (cluster.length && ev.start.getTime() >= clusterEnd) flush();
    const used = new Set(cluster.filter((c) => c.ev.end.getTime() > ev.start.getTime()).map((c) => c.col));
    let col = 0;
    while (used.has(col)) col++;
    cluster.push({ ev, col, cols: 1 });
    clusterEnd = Math.max(clusterEnd, ev.end.getTime());
  }
  flush();
  return placed;
}

function EventBlock<P>({ ev, onPress }: { ev: CalEvent<P>; onPress: (e: CalEvent<P>) => void }) {
  return (
    <Text
      numberOfLines={2}
      style={{ color: ev.text, textDecorationLine: ev.done ? "line-through" : "none", opacity: ev.done ? 0.55 : 1 }}
      className="text-[11px] leading-[14px]"
    >
      {ev.title}
    </Text>
  );
}

export function CalendarSurface<P>(props: Props<P>) {
  const { view } = props;
  if (view === "dayGridMonth") return <MonthGrid {...props} />;
  if (view === "listWeek") return <Agenda {...props} />;
  return <TimeGrid {...props} />;
}

// ------------------------------------------------------------------ Month

function MonthGrid<P>({ cursor, events, onEventPress, onSlotPress, onPickDay }: Props<P>) {
  const { start } = rangeFor("dayGridMonth", cursor);
  const days = Array.from({ length: 42 }, (_, i) => addDays(start, i));
  const today = new Date();
  const weekdays = days.slice(0, 7).map((d) => d.toLocaleDateString(undefined, { weekday: "short" }));
  return (
    <View className="flex-1 min-h-0">
      <View className="flex flex-row border-b border-white/[0.08]">
        {weekdays.map((w) => (
          <View key={w} className="flex-1 py-1.5 items-center">
            <Text className="text-[11px] font-medium text-[#8e8e8e]">{w}</Text>
          </View>
        ))}
      </View>
      <View className="flex-1 min-h-0">
        {Array.from({ length: 6 }, (_, r) => (
          <View key={r} className="flex-1 flex flex-row min-h-0">
            {days.slice(r * 7, r * 7 + 7).map((day) => {
              const dayEvents = events
                .filter((e) => isSameDay(e.start, day))
                .sort((a, b) => a.start.getTime() - b.start.getTime());
              const outside = day.getMonth() !== cursor.getMonth();
              const isToday = isSameDay(day, today);
              return (
                <RNPressable
                  key={day.toISOString()}
                  onPress={() => {
                    const s = new Date(day);
                    s.setHours(9, 0, 0, 0);
                    onSlotPress(s, new Date(s.getTime() + 3600_000));
                  }}
                  style={{ flex: 1, borderRightWidth: 1, borderBottomWidth: 1, borderColor: "rgba(255,255,255,0.06)", padding: 3, overflow: "hidden" }}
                >
                  <RNPressable onPress={() => onPickDay(day)} style={{ alignSelf: "flex-start" }}>
                    <RNView
                      style={{
                        minWidth: 20,
                        height: 20,
                        borderRadius: 10,
                        alignItems: "center",
                        justifyContent: "center",
                        backgroundColor: isToday ? "#38bdf8" : "transparent",
                      }}
                    >
                      <Text
                        className={`text-[11px] ${isToday ? "font-semibold text-[#082f49]" : outside ? "text-[#6b7280]" : "text-[#ececec]"}`}
                      >
                        {day.getDate()}
                      </Text>
                    </RNView>
                  </RNPressable>
                  {dayEvents.slice(0, 3).map((ev) => (
                    <RNPressable
                      key={ev.id}
                      onPress={() => onEventPress(ev)}
                      style={{
                        marginTop: 2,
                        paddingHorizontal: 4,
                        paddingVertical: 1,
                        borderRadius: 4,
                        backgroundColor: ev.bg,
                        borderLeftWidth: 2,
                        borderLeftColor: ev.border,
                      }}
                    >
                      <EventBlock ev={ev} onPress={onEventPress} />
                    </RNPressable>
                  ))}
                  {dayEvents.length > 3 ? (
                    <Text className="text-[10px] text-[#8e8e8e] mt-0.5">+{dayEvents.length - 3} more</Text>
                  ) : null}
                </RNPressable>
              );
            })}
          </View>
        ))}
      </View>
    </View>
  );
}

// ------------------------------------------------------------------ Week / Day

function TimeGrid<P>({ view, cursor, events, onEventPress, onSlotPress, onPickDay }: Props<P>) {
  const { start, end } = rangeFor(view, cursor);
  const dayCount = view === "timeGridDay" ? 1 : 7;
  const days = Array.from({ length: dayCount }, (_, i) => addDays(start, i));
  const [width, setWidth] = useState(0);
  const verticalRef = useRef<React.ComponentRef<typeof RNScrollView> | null>(null);
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 60_000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => {
    const t = setTimeout(() => verticalRef.current?.scrollTo({ y: 8 * HOUR_PX - 8, animated: false }), 50);
    return () => clearTimeout(t);
  }, [view, start.getTime()]);

  const dayWidth = Math.max(MIN_DAY_WIDTH, width ? (width - GUTTER) / dayCount : MIN_DAY_WIDTH);
  const contentWidth = GUTTER + dayWidth * dayCount;
  const perDay = useMemo(
    () =>
      days.map((day) =>
        layoutDay(events.filter((e) => e.start >= day && e.start < addDays(day, 1) && e.end > e.start)),
      ),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [events, start.getTime(), end.getTime()],
  );
  const nowTop = ((now.getHours() * 60 + now.getMinutes()) / 60) * HOUR_PX;

  return (
    <RNView style={{ flex: 1, minHeight: 0 }} onLayout={(e: LayoutChangeEvent) => setWidth(e.nativeEvent.layout.width)}>
      <RNScrollView horizontal style={{ flex: 1 }} contentContainerStyle={{ width: contentWidth }} showsHorizontalScrollIndicator={false}>
        <RNView style={{ width: contentWidth, flex: 1 }}>
          <RNView style={{ flexDirection: "row", marginLeft: GUTTER, borderBottomWidth: 1, borderColor: "rgba(255,255,255,0.08)" }}>
            {days.map((day) => {
              const isToday = isSameDay(day, now);
              return (
                <RNPressable key={day.toISOString()} onPress={() => onPickDay(day)} style={{ width: dayWidth, paddingVertical: 6, alignItems: "center" }}>
                  <Text className="text-[11px] text-[#8e8e8e]">{day.toLocaleDateString(undefined, { weekday: "short" })}</Text>
                  <RNView
                    style={{ minWidth: 24, height: 24, borderRadius: 12, alignItems: "center", justifyContent: "center", backgroundColor: isToday ? "#38bdf8" : "transparent" }}
                  >
                    <Text className={`text-xs font-semibold ${isToday ? "text-[#082f49]" : "text-[#ececec]"}`}>{day.getDate()}</Text>
                  </RNView>
                </RNPressable>
              );
            })}
          </RNView>
          <RNScrollView ref={verticalRef} style={{ flex: 1 }} nestedScrollEnabled>
            <RNView style={{ height: HOUR_PX * 24, width: contentWidth, flexDirection: "row" }}>
              <RNView style={{ width: GUTTER }}>
                {Array.from({ length: 24 }, (_, h) => (
                  <RNView key={h} style={{ height: HOUR_PX, paddingRight: 6, alignItems: "flex-end" }}>
                    {h > 0 ? (
                      <Text className="text-[10px] text-[#6b7280] -mt-1.5">
                        {new Date(2000, 0, 1, h).toLocaleTimeString(undefined, { hour: "numeric" })}
                      </Text>
                    ) : null}
                  </RNView>
                ))}
              </RNView>
              {days.map((day, di) => (
                <RNView key={day.toISOString()} style={{ width: dayWidth, borderLeftWidth: 1, borderColor: "rgba(255,255,255,0.06)" }}>
                  {Array.from({ length: 24 }, (_, h) => (
                    <RNPressable
                      key={h}
                      onPress={() => {
                        const s = startOfDay(day);
                        s.setHours(h, 0, 0, 0);
                        onSlotPress(s, new Date(s.getTime() + 3600_000));
                      }}
                      style={{ height: HOUR_PX, borderTopWidth: 1, borderColor: "rgba(255,255,255,0.05)" }}
                    />
                  ))}
                  {perDay[di].map(({ ev, col, cols }) => {
                    const top = ((ev.start.getHours() * 60 + ev.start.getMinutes()) / 60) * HOUR_PX;
                    const durMin = Math.max(20, (ev.end.getTime() - ev.start.getTime()) / 60000);
                    const height = Math.min(HOUR_PX * 24 - top, (durMin / 60) * HOUR_PX);
                    const w = (dayWidth - 4) / cols;
                    return (
                      <RNPressable
                        key={ev.id}
                        onPress={() => onEventPress(ev)}
                        style={{
                          position: "absolute",
                          top,
                          height: height - 1,
                          left: 2 + col * w,
                          width: w - 2,
                          backgroundColor: ev.bg,
                          borderLeftWidth: 3,
                          borderLeftColor: ev.border,
                          borderRadius: 6,
                          paddingHorizontal: 4,
                          paddingVertical: 2,
                          overflow: "hidden",
                          opacity: ev.done ? 0.55 : 1,
                        }}
                      >
                        <EventBlock ev={ev} onPress={onEventPress} />
                        {height > 34 ? (
                          <Text style={{ color: ev.text }} className="text-[10px] opacity-80">
                            {formatTime(ev.start)}
                          </Text>
                        ) : null}
                      </RNPressable>
                    );
                  })}
                  {isSameDay(day, now) ? (
                    <RNView pointerEvents="none" style={{ position: "absolute", left: 0, right: 0, top: nowTop, height: 2, backgroundColor: "#fb7185" }} />
                  ) : null}
                </RNView>
              ))}
            </RNView>
          </RNScrollView>
        </RNView>
      </RNScrollView>
    </RNView>
  );
}

// ------------------------------------------------------------------ Agenda

function Agenda<P>({ cursor, events, onEventPress }: Props<P>) {
  const { start } = rangeFor("listWeek", cursor);
  const days = Array.from({ length: 7 }, (_, i) => addDays(start, i));
  const today = new Date();
  const any = events.some((e) => e.start >= start && e.start < addDays(start, 7));
  return (
    <ScrollView className="flex-1" contentClassName="gap-3 p-1">
      {!any ? <Text className="text-xs text-[#8e8e8e] py-6 text-center">No events this week.</Text> : null}
      {days.map((day) => {
        const list = events.filter((e) => isSameDay(e.start, day)).sort((a, b) => a.start.getTime() - b.start.getTime());
        if (!list.length) return null;
        return (
          <View key={day.toISOString()} className="gap-1.5">
            <Text className={`text-xs font-semibold ${isSameDay(day, today) ? "text-sky-300" : "text-[#b4b4b4]"}`}>
              {day.toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" })}
            </Text>
            {list.map((ev) => (
              <RNPressable
                key={ev.id}
                onPress={() => onEventPress(ev)}
                style={{ flexDirection: "row", gap: 10, alignItems: "center", paddingVertical: 8, paddingHorizontal: 10, borderRadius: 8, backgroundColor: "#2a2a2a", borderLeftWidth: 3, borderLeftColor: ev.border, opacity: ev.done ? 0.55 : 1 }}
              >
                <Text className="text-[11px] text-[#8e8e8e] w-20">{formatTime(ev.start)}</Text>
                <Text className="flex-1 text-xs" style={{ textDecorationLine: ev.done ? "line-through" : "none" }}>
                  {ev.title}
                </Text>
              </RNPressable>
            ))}
          </View>
        );
      })}
    </ScrollView>
  );
}
