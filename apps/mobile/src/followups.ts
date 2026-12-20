/**
 * Mentor follow-ups on the phone: while the app runs (foreground, or in the background until the system suspends it),
 * a follow-up from the server is shown as a system notification. Tapping it opens the app on the chat.
 *
 * This is a local notification fed by the live connection to your Pacteus server, not a push service: when the phone has
 * suspended the app, follow-ups appear in the chat the next time you open it.
 */
import * as Notifications from "expo-notifications";
import { subscribeEvents } from "@pacteus/api";

let started = false;

export async function startFollowupNotifications(): Promise<void> {
  if (started) return;
  started = true;
  Notifications.setNotificationHandler({
    handleNotification: async () => ({ shouldShowBanner: true, shouldShowList: true, shouldPlaySound: true, shouldSetBadge: false }),
  });
  try {
    const cur = await Notifications.getPermissionsAsync();
    if (!cur.granted) await Notifications.requestPermissionsAsync();
    await Notifications.setNotificationChannelAsync("followups", { name: "Follow-ups", importance: Notifications.AndroidImportance.HIGH });
  } catch {
    // iOS has no channels; permission may be refused: the chat still shows everything
  }
  subscribeEvents((ev) => {
    const data = (ev.data ?? {}) as { category?: string; message?: string; source_context?: { phone?: boolean } };
    const isMentor = data.category === "mentor";
    const deliver = ev.event_type === "intervention.delivered" || (ev.event_type === "intervention.updated" && isMentor);
    if (!deliver || !data.message) return;
    if (isMentor && data.source_context?.phone === false) return;
    void Notifications.scheduleNotificationAsync({
      content: { title: isMentor ? "Pacteus · follow-up" : "Pacteus", body: String(data.message).slice(0, 300) },
      trigger: null,
    }).catch(() => {});
  });
}
