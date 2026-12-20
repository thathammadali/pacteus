import type { ComponentType } from "react";
import { cssInterop } from "nativewind";
import {
  Activity as _Activity, AlertCircle as _AlertCircle, AlertTriangle as _AlertTriangle, Award as _Award,
  Bell as _Bell, BookOpen as _BookOpen, Brain as _Brain, Briefcase as _Briefcase, Calendar as _Calendar,
  CalendarRange as _CalendarRange, Check as _Check, CheckCircle2 as _CheckCircle2, ChevronDown as _ChevronDown,
  ChevronLeft as _ChevronLeft, ChevronRight as _ChevronRight, Clock as _Clock, Compass as _Compass,
  Copy as _Copy, Cpu as _Cpu, Database as _Database, Download as _Download, Eye as _Eye, Feather as _Feather,
  Flag as _Flag, FolderKanban as _FolderKanban, History as _History, LayoutGrid as _LayoutGrid,
  Loader2 as _Loader2, Lock as _Lock, Menu as _Menu, MessageSquare as _MessageSquare, Minimize2 as _Minimize2,
  Pencil as _Pencil,
  Plus as _Plus, RefreshCw as _RefreshCw, RotateCcw as _RotateCcw, Scale as _Scale, Send as _Send,
  Server as _Server, Settings as _Settings, Shield as _Shield, ShieldAlert as _ShieldAlert,
  ShieldCheck as _ShieldCheck, Sliders as _Sliders, Sparkles as _Sparkles, Sun as _Sun, Terminal as _Terminal,
  Trash2 as _Trash2, TrendingUp as _TrendingUp, Upload as _Upload, User as _User, UserCheck as _UserCheck,
  Users as _Users, Wallet as _Wallet, X as _X,
} from "lucide-react-native";

/**
 * lucide icons made className-aware: `w-4 h-4 text-violet-400` sets size and colour on every platform.
 */
function wrap<T extends ComponentType<any>>(Icon: T): T {
  cssInterop(Icon as ComponentType<any>, {
    className: {
      target: "style",
      nativeStyleToProp: { color: "color", width: "width", height: "height" },
    },
  } as never);
  return Icon;
}

export const Activity = wrap(_Activity);
export const AlertCircle = wrap(_AlertCircle);
export const AlertTriangle = wrap(_AlertTriangle);
export const Award = wrap(_Award);
export const Bell = wrap(_Bell);
export const BookOpen = wrap(_BookOpen);
export const Brain = wrap(_Brain);
export const Briefcase = wrap(_Briefcase);
export const Calendar = wrap(_Calendar);
export const CalendarRange = wrap(_CalendarRange);
export const Check = wrap(_Check);
export const CheckCircle2 = wrap(_CheckCircle2);
export const ChevronDown = wrap(_ChevronDown);
export const ChevronLeft = wrap(_ChevronLeft);
export const ChevronRight = wrap(_ChevronRight);
export const Clock = wrap(_Clock);
export const Compass = wrap(_Compass);
export const Copy = wrap(_Copy);
export const Cpu = wrap(_Cpu);
export const Database = wrap(_Database);
export const Download = wrap(_Download);
export const Eye = wrap(_Eye);
export const Feather = wrap(_Feather);
export const Flag = wrap(_Flag);
export const FolderKanban = wrap(_FolderKanban);
export const History = wrap(_History);
export const LayoutGrid = wrap(_LayoutGrid);
export const Loader2 = wrap(_Loader2);
export const Lock = wrap(_Lock);
export const Menu = wrap(_Menu);
export const MessageSquare = wrap(_MessageSquare);
export const Minimize2 = wrap(_Minimize2);
export const Pencil = wrap(_Pencil);
export const Plus = wrap(_Plus);
export const RefreshCw = wrap(_RefreshCw);
export const RotateCcw = wrap(_RotateCcw);
export const Scale = wrap(_Scale);
export const Send = wrap(_Send);
export const Server = wrap(_Server);
export const Settings = wrap(_Settings);
export const Shield = wrap(_Shield);
export const ShieldAlert = wrap(_ShieldAlert);
export const ShieldCheck = wrap(_ShieldCheck);
export const Sliders = wrap(_Sliders);
export const Sparkles = wrap(_Sparkles);
export const Sun = wrap(_Sun);
export const Terminal = wrap(_Terminal);
export const Trash2 = wrap(_Trash2);
export const TrendingUp = wrap(_TrendingUp);
export const Upload = wrap(_Upload);
export const User = wrap(_User);
export const UserCheck = wrap(_UserCheck);
export const Users = wrap(_Users);
export const Wallet = wrap(_Wallet);
export const X = wrap(_X);
