/**
 * Restrained isometric single-stroke aperture mark inspired by @lucasmarkes/hairline.
 * Kept strictly decorative (aria-hidden) and compact so it supports orientation without filler.
 */
export function HairlineMark({ className = 'hairline-figure' }: { className?: string }) {
  return (
    <svg
      className={className}
      viewBox="0 0 88 88"
      fill="none"
      aria-hidden="true"
    >
      {/* Isometric enclosure silhouette */}
      <path
        d="M44 10 L74 27 L74 61 L44 78 L14 61 L14 27 Z"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinejoin="round"
      />
      {/* Isometric lens plane crease */}
      <path
        d="M14 27 L44 44 L74 27 M44 44 L44 78"
        stroke="currentColor"
        strokeWidth="1.1"
        strokeLinejoin="round"
        opacity="0.55"
      />
      {/* Optical sensor aperture (accent highlight stroke) */}
      <circle
        className="hairline-figure__accent"
        cx="44"
        cy="44"
        r="13"
        strokeWidth="1.6"
      />
      <circle cx="44" cy="44" r="4" stroke="currentColor" strokeWidth="1.3" />
    </svg>
  );
}
