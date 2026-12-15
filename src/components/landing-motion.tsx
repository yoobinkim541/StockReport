'use client';

import { useEffect, useRef, useState } from 'react';

const still = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

// Page-level motion that spans server-rendered parts: the header, its section links and
// the reveal of each section as it scrolls in. Content stays visible without JavaScript
// because hiding starts only once this runs and motion is allowed.
export function LandingMotion() {
  useEffect(() => {
    const root = document.documentElement;
    const header = document.querySelector('header')!;
    const links = [...document.querySelectorAll<HTMLAnchorElement>('nav a[href^="#"]')];
    const scrolled = () => header.toggleAttribute('data-scrolled', scrollY > 8);
    scrolled();
    addEventListener('scroll', scrolled, { passive: true });

    // The section crossing the upper third of the viewport is the current one; the hero clears it.
    const spy = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const chapter = (entry.target as HTMLElement).dataset.chapter;
        for (const link of links) {
          if (link.hash === `#${chapter}`) link.setAttribute('aria-current', 'location');
          else link.removeAttribute('aria-current');
        }
      }
    }, { rootMargin: '-35% 0px -60% 0px' });
    document.querySelectorAll('[data-chapter]').forEach(section => spy.observe(section));

    let reveal: IntersectionObserver | undefined;
    if (!still()) {
      root.classList.add('motion');
      reveal = new IntersectionObserver(entries => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          entry.target.setAttribute('data-shown', '');
          reveal!.unobserve(entry.target);
        }
      }, { rootMargin: '0px 0px -12% 0px' });
      document.querySelectorAll('[data-reveal]').forEach(element => reveal!.observe(element));
    }
    return () => {
      removeEventListener('scroll', scrolled);
      spy.disconnect();
      reveal?.disconnect();
      root.classList.remove('motion');
    };
  }, []);
  return null;
}

/**
 * Eases a displayed number toward `value`. Jumps while `instant` (e.g. scrubbing) and when
 * `group` changes, so switching to another stock never counts across unrelated prices.
 */
export function useTween(value: number, instant = false, group: unknown = null, duration = 520) {
  const [shown, setShown] = useState(value);
  const from = useRef(value);
  const last = useRef(group);
  useEffect(() => {
    if (instant || last.current !== group || still()) {
      last.current = group;
      from.current = value;
      setShown(value);
      return;
    }
    const start = performance.now();
    const origin = from.current;
    let frame = 0;
    const step = (now: number) => {
      const t = Math.min(1, (now - start) / duration);
      const next = origin + (value - origin) * (1 - (1 - t) ** 3);
      from.current = next;
      setShown(next);
      if (t < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [value, instant, group, duration]);
  return last.current === group ? shown : value;
}
