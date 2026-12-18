"use client";

import { useCallback, useLayoutEffect, useRef, useState, type KeyboardEvent, type RefObject, type UIEvent, type WheelEvent as ReactWheelEvent } from "react";

export type ConversationScrollSnapshot = { top: number; followLatest: boolean };

type Options = {
  areaRef: RefObject<HTMLElement | null>;
  conversationKey: string;
  contentVersion: string | number;
  memory: Map<string, ConversationScrollSnapshot>;
};

const NEAR_BOTTOM_PX = 96;

export function useConversationAutoFollow({ areaRef, conversationKey, contentVersion, memory }: Options) {
  const followRef = useRef(true);
  const activeKeyRef = useRef(conversationKey);
  const previousKeyRef = useRef<string | null>(null);
  const frameRef = useRef<number | null>(null);
  const manualIntentRef = useRef(false);
  const manualIntentTimerRef = useRef<number | null>(null);
  const smoothJumpRef = useRef(false);
  const lastScrollTopRef = useRef(0);
  const [showJump, setShowJump] = useState(false);
  const [contentElement, setContentElement] = useState<HTMLElement | null>(null);

  const distanceFromLatest = useCallback((area: HTMLElement) => area.scrollHeight - area.scrollTop - area.clientHeight, []);

  const remember = useCallback((area: HTMLElement, followLatest: boolean) => {
    memory.set(activeKeyRef.current, { top: area.scrollTop, followLatest });
  }, [memory]);

  const updateJump = useCallback((area: HTMLElement, visible: boolean) => {
    setShowJump((current) => current === visible ? current : visible);
    remember(area, followRef.current);
  }, [remember]);

  const cancelPendingFollow = useCallback(() => {
    if (frameRef.current !== null) cancelAnimationFrame(frameRef.current);
    frameRef.current = null;
  }, []);

  const scheduleFollow = useCallback(() => {
    cancelPendingFollow();
    frameRef.current = requestAnimationFrame(() => {
      frameRef.current = null;
      const area = areaRef.current;
      if (!area || !followRef.current) return;
      // Assigning scrollTop is instantaneous. Streaming deltas are therefore coalesced
      // to at most one bounded scroll update per animation frame, without CSS smooth
      // motion being restarted for every generated token.
      area.scrollTop = area.scrollHeight;
      lastScrollTopRef.current = area.scrollTop;
      setShowJump(false);
      remember(area, true);
    });
  }, [areaRef, cancelPendingFollow, remember]);

  const setFollowing = useCallback((area: HTMLElement, followLatest: boolean) => {
    followRef.current = followLatest;
    updateJump(area, !followLatest && distanceFromLatest(area) > NEAR_BOTTOM_PX);
  }, [distanceFromLatest, updateJump]);

  const refreshAfterManualIntent = useCallback((deltaY?: number) => {
    manualIntentRef.current = true;
    if (deltaY !== undefined && deltaY < 0) {
      const area = areaRef.current;
      if (area) {
        smoothJumpRef.current = false;
        cancelPendingFollow();
        setFollowing(area, false);
      }
    }
    if (manualIntentTimerRef.current !== null) window.clearTimeout(manualIntentTimerRef.current);
    manualIntentTimerRef.current = window.setTimeout(() => {
      manualIntentRef.current = false;
      manualIntentTimerRef.current = null;
    }, 500);
  }, [areaRef, cancelPendingFollow, setFollowing]);

  const onWheel = useCallback((event: ReactWheelEvent<HTMLElement>) => {
    refreshAfterManualIntent(event.deltaY);
  }, [refreshAfterManualIntent]);
  const onTouchStart = useCallback(() => refreshAfterManualIntent(), [refreshAfterManualIntent]);
  const onPointerDown = useCallback(() => refreshAfterManualIntent(), [refreshAfterManualIntent]);

  const onScroll = useCallback((event: UIEvent<HTMLElement>) => {
    const area = event.currentTarget;
    const nearLatest = distanceFromLatest(area) <= NEAR_BOTTOM_PX;
    const manual = manualIntentRef.current;
    manualIntentRef.current = false;
    if (manualIntentTimerRef.current !== null) window.clearTimeout(manualIntentTimerRef.current);
    manualIntentTimerRef.current = null;

    if (smoothJumpRef.current && !manual) {
      lastScrollTopRef.current = area.scrollTop;
      if (nearLatest) smoothJumpRef.current = false;
      updateJump(area, false);
      return;
    }

    if (nearLatest) {
      smoothJumpRef.current = false;
      setFollowing(area, true);
      scheduleFollow();
    } else if (manual) {
      smoothJumpRef.current = false;
      cancelPendingFollow();
      setFollowing(area, false);
    } else if (followRef.current) {
      scheduleFollow();
    } else {
      updateJump(area, true);
    }
    lastScrollTopRef.current = area.scrollTop;
  }, [cancelPendingFollow, distanceFromLatest, scheduleFollow, setFollowing, updateJump]);

  const onKeyboardScroll = useCallback((event: KeyboardEvent<HTMLElement>) => {
    if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)) refreshAfterManualIntent();
  }, [refreshAfterManualIntent]);

  const contentRef = useCallback((element: HTMLElement | null) => setContentElement(element), []);

  useLayoutEffect(() => {
    const area = areaRef.current;
    if (!area) return;
    activeKeyRef.current = conversationKey;

    if (previousKeyRef.current !== conversationKey) {
      previousKeyRef.current = conversationKey;
      const previous = memory.get(conversationKey);
      followRef.current = previous?.followLatest ?? true;
      if (previous && !previous.followLatest) {
        area.scrollTop = previous.top;
        lastScrollTopRef.current = area.scrollTop;
        updateJump(area, distanceFromLatest(area) > NEAR_BOTTOM_PX);
      } else {
        setShowJump(false);
      }
    }

    if (followRef.current) scheduleFollow();
    else updateJump(area, distanceFromLatest(area) > NEAR_BOTTOM_PX);
  }, [areaRef, conversationKey, contentVersion, distanceFromLatest, memory, scheduleFollow, updateJump]);

  useLayoutEffect(() => {
    if (!contentElement || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      const area = areaRef.current;
      if (!area) return;
      if (followRef.current) scheduleFollow();
      else updateJump(area, distanceFromLatest(area) > NEAR_BOTTOM_PX);
    });
    observer.observe(contentElement);
    return () => observer.disconnect();
  }, [areaRef, contentElement, distanceFromLatest, scheduleFollow, updateJump]);

  const jumpToLatest = useCallback(() => {
    const area = areaRef.current;
    if (!area) return;
    followRef.current = true;
    setShowJump(false);
    smoothJumpRef.current = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    area.scrollTo({ top: area.scrollHeight, behavior: smoothJumpRef.current ? "smooth" : "auto" });
    if (!smoothJumpRef.current) {
      area.scrollTop = area.scrollHeight;
      remember(area, true);
    }
  }, [areaRef, remember]);

  const resumeFollowing = useCallback(() => {
    const area = areaRef.current;
    if (!area) return;
    smoothJumpRef.current = false;
    setFollowing(area, true);
    scheduleFollow();
  }, [areaRef, scheduleFollow, setFollowing]);

  useLayoutEffect(() => () => {
    cancelPendingFollow();
    if (manualIntentTimerRef.current !== null) window.clearTimeout(manualIntentTimerRef.current);
  }, [cancelPendingFollow]);

  return {
    contentRef,
    showJump,
    jumpToLatest,
    resumeFollowing,
    onScroll,
    onWheel,
    onTouchStart,
    onPointerDown,
    onKeyDown: onKeyboardScroll,
  };
}
