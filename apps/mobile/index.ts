import { registerRootComponent } from "expo";
import { App } from "@pacteus/app";
import { startFollowupNotifications } from "./src/followups";

registerRootComponent(App);
void startFollowupNotifications();
