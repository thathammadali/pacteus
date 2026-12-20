import React, {
  Children,
  cloneElement,
  createContext,
  isValidElement,
  useContext,
  useMemo,
  useState,
  type ReactElement,
  type ReactNode,
} from "react";
import {
  Modal as RNModal,
  Platform,
  Pressable as RNPressable,
  ScrollView as RNScrollView,
  Text as RNText,
  TextInput as RNTextInput,
  View as RNView,
  useWindowDimensions,
  type PressableProps,
  type ScrollViewProps,
  type TextInputProps,
  type TextProps,
  type ViewProps,
} from "react-native";
import { ChevronDown, Check as CheckIcon } from "./icons";
import { useTheme } from "../theme/ThemeProvider";
import {
  colSpanFor,
  mergeTextClasses,
  normalizeFlex,
  parseGrid,
  splitTextClasses,
  stripGridClasses,
  tokens,
} from "./classes";

/**
 * Cross-platform primitives with web-like ergonomics.
 *
 * They render real React Native components (so the same code runs natively on iOS/Android and,
 * through react-native-web, in the browser and in Tauri), but accept the Tailwind classes the
 * original web UI used: row-by-default `flex`, `grid grid-cols-N`, text classes on containers and
 * raw text directly inside containers.
 */

const DEFAULT_TEXT = "text-[#ececec]";
const TextContext = createContext<string>("");

type Cls = { className?: string };
type RefProp<T> = { ref?: React.Ref<T> };
type ViewRef = React.ComponentRef<typeof RNView>;
type ScrollRef = React.ComponentRef<typeof RNScrollView>;
type InputRef = React.ComponentRef<typeof RNTextInput>;

function hasColor(textClasses: string): boolean {
  return tokens(textClasses).some((t) => /^text-(white|black|transparent|current|\[#|\[rgb|[a-z]+-\d{2,3})/.test(t));
}

function isTextElement(node: ReactNode): boolean {
  return isValidElement(node) && Boolean((node.type as { __isText?: boolean }).__isText);
}

function isPrimitive(node: ReactNode): node is string | number {
  return typeof node === "string" || typeof node === "number";
}

/**
 * React Native only allows strings inside <Text>. Wrap runs of strings / <Text> siblings so authors
 * can write `<View>Hello <Text>world</Text></View>`.
 */
function wrapChildren(children: ReactNode): ReactNode {
  const arr = Children.toArray(children);
  if (!arr.some(isPrimitive)) return children;
  const out: ReactNode[] = [];
  let run: ReactNode[] = [];
  const flush = (key: string) => {
    if (!run.length) return;
    const onlyBlank = run.every((r) => isPrimitive(r) && String(r).trim() === "");
    if (!onlyBlank) out.push(<Text key={key}>{run}</Text>);
    run = [];
  };
  arr.forEach((child, i) => {
    if (isPrimitive(child) || isTextElement(child)) run.push(child);
    else {
      flush(`run-${i}`);
      out.push(child);
    }
  });
  flush("run-end");
  return out;
}

function useTextScope(textClasses: string): { scoped: string; wrap: (n: ReactNode) => ReactNode } {
  const inherited = useContext(TextContext);
  const scoped = textClasses ? mergeTextClasses(inherited, textClasses) : inherited;
  return { scoped, wrap: wrapChildren };
}

// ---------------------------------------------------------------- Text

export function Text({ className, children, numberOfLines, style, ...rest }: TextProps & Cls) {
  const inherited = useContext(TextContext);
  const { theme } = useTheme();
  const { text, rest: other } = splitTextClasses(className);
  const merged = mergeTextClasses(inherited, text);
  const explicitColor = hasColor(merged);
  const withColor = explicitColor ? merged : mergeTextClasses(DEFAULT_TEXT, merged);
  const lines =
    numberOfLines ??
    (tokens(withColor).includes("truncate")
      ? 1
      : Number(tokens(withColor).find((t) => t.startsWith("line-clamp-"))?.split("-")[2]) || undefined);
  const cls = [withColor.replace(/\btruncate\b|\bline-clamp-\d+\b/g, ""), other].filter(Boolean).join(" ");
  const nested = <TextContext.Provider value={withColor}>{children}</TextContext.Provider>;
  const resolvedStyle = explicitColor ? style : [{ color: theme.text }, style];
  return (
    <RNText {...rest} style={resolvedStyle} numberOfLines={lines} className={cls} ellipsizeMode="tail">
      {nested}
    </RNText>
  );
}
(Text as unknown as { __isText: boolean }).__isText = true;

// ---------------------------------------------------------------- View

function GridView({ className, children, ...rest }: ViewProps & Cls) {
  const { width } = useWindowDimensions();
  const spec = parseGrid(className)!;
  const cols = spec.columns(width);
  const items = Children.toArray(children).filter(isValidElement) as ReactElement<Cls>[];
  const half = spec.gapPx / 2;
  const halfRow = spec.rowGapPx / 2;
  return (
    <RNView
      {...rest}
      className={stripGridClasses(normalizeFlex(splitTextClasses(className).rest))}
      style={[
        { flexDirection: "row", flexWrap: "wrap", marginHorizontal: -half, marginVertical: -halfRow },
        rest.style,
      ]}
    >
      {items.map((child, i) => {
        const span = colSpanFor(child.props.className, width, cols);
        const cleaned = child.props.className
          ? cloneElement(child, { className: tokens(child.props.className).filter((t) => !/(^|:)col-span-\d+$/.test(t)).join(" ") })
          : child;
        return (
          <RNView
            key={child.key ?? i}
            style={{ width: `${(span / cols) * 100}%`, paddingHorizontal: half, paddingVertical: halfRow }}
          >
            {cleaned}
          </RNView>
        );
      })}
    </RNView>
  );
}

export function View({ className, children, ...rest }: ViewProps & Cls & RefProp<ViewRef>) {
  const { text, rest: own } = splitTextClasses(className);
  const { scoped, wrap } = useTextScope(text);
  if (tokens(className).includes("grid")) {
    return (
      <TextContext.Provider value={scoped}>
        <GridView className={className} {...rest}>
          {children}
        </GridView>
      </TextContext.Provider>
    );
  }
  const body = <RNView {...rest} className={normalizeFlex(own)}>{wrap(children)}</RNView>;
  return text ? <TextContext.Provider value={scoped}>{body}</TextContext.Provider> : body;
}

// ---------------------------------------------------------------- Pressable

export function Pressable({ className, children, ...rest }: PressableProps & Cls & RefProp<ViewRef>) {
  const { text, rest: own } = splitTextClasses(className);
  const { scoped, wrap } = useTextScope(text);
  const content =
    typeof children === "function"
      ? children
      : wrap(children as ReactNode);
  const body = (
    <RNPressable {...rest} className={normalizeFlex(rest.disabled ? `${own ?? ""} opacity-40` : own)}>
      {content as ReactNode}
    </RNPressable>
  );
  return text ? <TextContext.Provider value={scoped}>{body}</TextContext.Provider> : body;
}

// ---------------------------------------------------------------- ScrollView

const CONTENT_LAYOUT = /^(?:[a-z0-9-]+:)*(?:p[xytblr]?-[^\s]+|gap(?:-[xy])?-[^\s]+|space-[xy]-[^\s]+)$/;

export function ScrollView({
  className,
  contentClassName,
  children,
  ...rest
}: ScrollViewProps & Cls & RefProp<ScrollRef> & { contentClassName?: string }) {
  const split = splitTextClasses(className);
  const text = split.text;
  // Padding and gaps on a web scroll container apply to its content, not to the viewport.
  const outerToks: string[] = [];
  const contentToks: string[] = [];
  for (const t of tokens(split.rest)) (CONTENT_LAYOUT.test(t) ? contentToks : outerToks).push(t);
  const own = outerToks.join(" ");
  contentClassName = [contentClassName, contentToks.join(" ")].filter(Boolean).join(" ") || undefined;
  const { scoped, wrap } = useTextScope(text);
  const body = (
    <RNScrollView
      keyboardShouldPersistTaps="handled"
      {...rest}
      className={normalizeFlex(own)}
      contentContainerClassName={contentClassName}
    >
      {wrap(children)}
    </RNScrollView>
  );
  return text ? <TextContext.Provider value={scoped}>{body}</TextContext.Provider> : body;
}

// ---------------------------------------------------------------- TextInput

export function TextInput({
  className,
  multiline,
  rows,
  editable,
  disabled,
  ...rest
}: TextInputProps & Cls & RefProp<InputRef> & { rows?: number; disabled?: boolean }) {
  const cls = [
    "outline-none",
    multiline ? "align-top" : "",
    className ?? "",
    hasColor(className ?? "") ? "" : DEFAULT_TEXT,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <RNTextInput
      placeholderTextColor="#8e8e8e"
      selectionColor="#a78bfa"
      autoCapitalize="none"
      autoCorrect={false}
      {...rest}
      multiline={multiline}
      numberOfLines={multiline ? rows : undefined}
      textAlignVertical={multiline ? "top" : undefined}
      editable={editable ?? !disabled}
      className={cls}
    />
  );
}

// ---------------------------------------------------------------- Select

export interface SelectOptionProps {
  value: string;
  children?: ReactNode;
  disabled?: boolean;
}
/** Declarative option, mirrors <option>. Only read by <Select>. */
export function SelectOption(_props: SelectOptionProps): null {
  return null;
}

export function Select({
  value,
  onValueChange,
  children,
  className,
  disabled,
  placeholder = "Select…",
}: {
  value: string;
  onValueChange: (value: string) => void;
  children: ReactNode;
  className?: string;
  disabled?: boolean;
  placeholder?: string;
}) {
  const [open, setOpen] = useState(false);
  const options = useMemo(
    () =>
      (Children.toArray(children).filter(isValidElement) as ReactElement<SelectOptionProps>[]).map((c) => ({
        value: c.props.value,
        label: Children.toArray(c.props.children).join(""),
        disabled: c.props.disabled,
      })),
    [children],
  );
  const current = options.find((o) => o.value === value);
  return (
    <>
      <Pressable
        disabled={disabled}
        onPress={() => setOpen(true)}
        className={`flex flex-row items-center justify-between gap-2 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 disabled:opacity-40 ${className ?? ""}`}
      >
        <Text className="text-xs text-[#ececec] flex-1" numberOfLines={1}>
          {current?.label ?? placeholder}
        </Text>
        <ChevronDown className="w-3.5 h-3.5 text-[#8e8e8e]" />
      </Pressable>
      <Modal visible={open} transparent animationType="fade" onRequestClose={() => setOpen(false)}>
        <RNPressable className="flex-1 items-center justify-center bg-black/60 p-6" onPress={() => setOpen(false)}>
          <RNPressable className="w-full max-w-sm max-h-[70%] rounded-xl bg-[#2a2a2a] border border-white/[0.1] overflow-hidden">
            <RNScrollView>
              {options.map((o) => (
                <Pressable
                  key={o.value}
                  disabled={o.disabled}
                  onPress={() => {
                    onValueChange(o.value);
                    setOpen(false);
                  }}
                  className="flex flex-row items-center justify-between px-4 py-3 border-b border-white/[0.06] active:bg-white/[0.06]"
                >
                  <Text className={`text-sm ${o.value === value ? "text-white font-semibold" : "text-[#b4b4b4]"}`}>
                    {o.label}
                  </Text>
                  {o.value === value ? <CheckIcon className="w-4 h-4 text-emerald-400" /> : null}
                </Pressable>
              ))}
            </RNScrollView>
          </RNPressable>
        </RNPressable>
      </Modal>
    </>
  );
}

// ---------------------------------------------------------------- Checkbox

export function Checkbox({
  checked,
  onChange,
  disabled,
  className,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <Pressable
      accessibilityRole="checkbox"
      accessibilityState={{ checked, disabled }}
      disabled={disabled}
      onPress={() => onChange(!checked)}
      className={`w-4 h-4 rounded border items-center justify-center ${
        checked ? "bg-violet-500 border-violet-400" : "bg-[#212121] border-white/[0.25]"
      } disabled:opacity-40 ${className ?? ""}`}
    >
      {checked ? <CheckIcon className="w-3 h-3 text-white" /> : null}
    </Pressable>
  );
}

// ---------------------------------------------------------------- Modal re-export

export const Modal = RNModal;

// ---------------------------------------------------------------- DateTimeInput

type DateTimeKind = "datetime-local" | "date" | "time";
const DATETIME_PLACEHOLDER: Record<DateTimeKind, string> = {
  "datetime-local": "YYYY-MM-DD HH:mm",
  date: "YYYY-MM-DD",
  time: "HH:mm",
};

/**
 * Web: the browser's native picker. Native: a text field using the same canonical value format
 * (`YYYY-MM-DDTHH:mm`, shown with a space) so callers see identical strings on every platform.
 */
export function DateTimeInput({
  kind = "datetime-local",
  value,
  onChangeValue,
  className,
  disabled,
}: {
  kind?: DateTimeKind;
  value: string;
  onChangeValue: (value: string) => void;
  className?: string;
  disabled?: boolean;
}) {
  const boxClass = `bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2 text-xs text-[#ececec] ${className ?? ""}`;
  if (Platform.OS === "web") {
    const style = {
      colorScheme: "dark",
      background: "transparent",
      color: "inherit",
      border: "none",
      outline: "none",
      font: "inherit",
      width: "100%",
    } as const;
    return (
      <RNView className={boxClass}>
        {React.createElement("input", {
          type: kind,
          value,
          disabled,
          style,
          onChange: (e: { target: { value: string } }) => onChangeValue(e.target.value),
        })}
      </RNView>
    );
  }
  return (
    <TextInput
      value={kind === "datetime-local" ? value.replace("T", " ") : value}
      onChangeText={(v) => onChangeValue(kind === "datetime-local" ? v.replace(" ", "T") : v)}
      placeholder={DATETIME_PLACEHOLDER[kind]}
      editable={!disabled}
      className={boxClass}
    />
  );
}
