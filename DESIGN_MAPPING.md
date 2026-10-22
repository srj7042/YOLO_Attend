# Existing design -> Compose

Source: `templates/base.html`, `templates/auth/login.html`, role dashboard templates, teacher attendance and student verification templates.

Preserve navy brand #0F204C, light brand #1C3B78, red #E1251B, green #2DA84F, gold #F59E0B. Light backgrounds #F4F6F9/#FFFFFF/#FAFAFA; text #111827/#374151/#6B7280. Dark backgrounds #0B1120/#111827/#1F2937; text #F9FAFB/#E5E7EB/#9CA3AF. Drawer #0C0F1A (dark #030712), muted #94A3B8.

Cards: 16dp corners, subtle borders/shadows, 18–22dp desktop padding adapted to 14–16dp phones. Statistics retain two-column phone layout. Navigation retains dark drawer, SmartAttend identity and role labels. Tables adapt to horizontally scrolling or clearly labelled native rows; no invented product branding.

Original fonts: Exo 2 body, Rajdhani headings, Share Tech Mono metrics; auth uses Inter/Manrope. Bundle licensed originals if available; system fallback must be documented as a fidelity gap, not called identical. Native Material 3 defaults must be overridden with these colors. Compare on-device screenshots before claiming visual parity.
