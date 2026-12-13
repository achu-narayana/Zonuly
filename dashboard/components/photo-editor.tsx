"use client";

/*  The profile photo, handled the way messaging apps do it (2026-12-13, his ask: "it should have all these options" —
 *  view, change, edit, remove). Tapping the photo opens a menu; View opens it large; a new photo first goes through
 *  the editor (drag to place it, zoom, inside the circle), and only the square under the circle is sent: 256 px JPEG,
 *  well under the API's 400 kB limit. Remove takes the account back to its initial. */

import { useEffect, useRef, useState } from "react";
import { DropdownMenu, Dialog } from "radix-ui";
import { Camera, Eye, ImagePlus, Trash2, X, ZoomIn, ZoomOut } from "lucide-react";
import { Avatar } from "@/components/avatar";
import { avatarUrl, type Profile } from "@/lib/reports";
import { Button } from "@/components/ui/primitives";

const OUT = 256;          // the saved photo's side, px
const VIEW = 280;         // the editor's square, px
const MAX_ZOOM = 4;

const itemCls =
  "flex cursor-pointer items-center gap-2.5 rounded-md px-3 py-2 text-[13px] text-ink outline-none select-none " +
  "data-[highlighted]:bg-surface-2 data-[disabled]:pointer-events-none data-[disabled]:opacity-50";

export function PhotoMenu({ profile, busy, onPicked, onRemove }: {
  profile: Profile;
  busy: boolean;
  onPicked: (dataUrl: string) => Promise<void> | void;
  onRemove: () => Promise<void> | void;
}) {
  const picker = useRef<HTMLInputElement>(null);
  const [viewing, setViewing] = useState(false);
  const [editing, setEditing] = useState<File | null>(null);
  const has = Boolean(profile.avatar);

  return (
    <>
      <DropdownMenu.Root>
        <DropdownMenu.Trigger asChild disabled={busy}>
          <button
            type="button"
            className="group relative rounded-full focus-visible:outline-2 focus-visible:outline-offset-2"
            aria-label="Profile photo options"
            title="Profile photo"
          >
            <Avatar profile={profile} size={72} />
            <span className="absolute -right-0.5 -bottom-0.5 flex h-6 w-6 items-center justify-center rounded-full border border-line-strong bg-surface text-ink-2 group-hover:text-ink">
              <Camera size={12} />
            </span>
          </button>
        </DropdownMenu.Trigger>
        <DropdownMenu.Portal>
          <DropdownMenu.Content
            align="start" sideOffset={8}
            className="z-50 min-w-[190px] rounded-lg border border-line bg-surface p-1 shadow-lg"
          >
            {has && (
              <DropdownMenu.Item className={itemCls} onSelect={() => setViewing(true)}>
                <Eye size={15} /> View photo
              </DropdownMenu.Item>
            )}
            <DropdownMenu.Item className={itemCls} onSelect={() => picker.current?.click()}>
              <ImagePlus size={15} /> {has ? "Change photo" : "Add photo"}
            </DropdownMenu.Item>
            {has && (
              <>
                <DropdownMenu.Separator className="my-1 h-px bg-line" />
                <DropdownMenu.Item className={`${itemCls} text-[var(--bad-ink)]`} onSelect={() => void onRemove()}>
                  <Trash2 size={15} /> Remove photo
                </DropdownMenu.Item>
              </>
            )}
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>

      <input
        ref={picker} type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden
        onChange={(e) => {
          const f = e.target.files?.[0];
          e.target.value = "";
          if (f) setEditing(f);
        }}
      />

      {has && profile.avatar && (
        <PhotoViewer open={viewing} onOpenChange={setViewing} src={avatarUrl(profile.avatar)} name={profile.name} />
      )}
      {editing && (
        <PhotoCropper
          file={editing}
          onCancel={() => setEditing(null)}
          onSave={async (url) => {
            await onPicked(url);
            setEditing(null);
          }}
        />
      )}
    </>
  );
}

function Frame({ open, onOpenChange, title, children }: {
  open: boolean; onOpenChange: (o: boolean) => void; title: string; children: React.ReactNode;
}) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/60 backdrop-blur-[2px]" />
        <Dialog.Content
          className="fixed top-1/2 left-1/2 z-50 w-[min(92vw,420px)] -translate-x-1/2 -translate-y-1/2 rounded-xl border border-line bg-surface p-5 shadow-2xl outline-none"
          aria-describedby={undefined}
        >
          <div className="mb-4 flex items-center justify-between">
            <Dialog.Title className="text-[15px] font-semibold text-ink">{title}</Dialog.Title>
            <Dialog.Close className="rounded-md p-1 text-ink-2 hover:bg-surface-2 hover:text-ink" aria-label="Close">
              <X size={16} />
            </Dialog.Close>
          </div>
          {children}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function PhotoViewer({ open, onOpenChange, src, name }: {
  open: boolean; onOpenChange: (o: boolean) => void; src: string; name: string | null;
}) {
  return (
    <Frame open={open} onOpenChange={onOpenChange} title={name ? `${name}'s photo` : "Your photo"}>
      {/* eslint-disable-next-line @next/next/no-img-element -- a private picture behind sign-in */}
      <img src={src} alt="Profile photo" className="mx-auto aspect-square w-full max-w-[360px] rounded-lg object-cover" />
      <p className="mt-3 text-center">
        <a href={src} target="_blank" rel="noopener" className="text-[12.5px] text-ink-2 underline underline-offset-2 hover:text-ink">
          Open in a new tab
        </a>
      </p>
    </Frame>
  );
}

type Place = { zoom: number; x: number; y: number };

/** Keep the image covering the square: its top-left can move only between (VIEW - size) and 0. */
function clamp(p: Place, base: number, w: number, h: number): Place {
  const s = base * p.zoom;
  return { zoom: p.zoom, x: Math.min(0, Math.max(VIEW - w * s, p.x)), y: Math.min(0, Math.max(VIEW - h * s, p.y)) };
}

function PhotoCropper({ file, onCancel, onSave }: {
  file: File; onCancel: () => void; onSave: (dataUrl: string) => Promise<void>;
}) {
  const [img, setImg] = useState<HTMLImageElement | null>(null);
  const [src, setSrc] = useState<string | null>(null);
  const [place, setPlace] = useState<Place>({ zoom: 1, x: 0, y: 0 });
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const drag = useRef<{ px: number; py: number; x: number; y: number } | null>(null);

  const notImage = !file.type.startsWith("image/");
  const [dragging, setDragging] = useState(false);

  useEffect(() => {
    if (notImage) return;
    const url = URL.createObjectURL(file);
    const im = new Image();
    im.onload = () => {
      const base = VIEW / Math.min(im.naturalWidth, im.naturalHeight);
      setImg(im);
      setSrc(url);
      setPlace({ zoom: 1, x: (VIEW - im.naturalWidth * base) / 2, y: (VIEW - im.naturalHeight * base) / 2 });
    };
    im.onerror = () => setError("This picture can't be opened. Try a JPEG or PNG.");
    im.src = url;
    return () => URL.revokeObjectURL(url);
  }, [file, notImage]);

  const base = img ? VIEW / Math.min(img.naturalWidth, img.naturalHeight) : 1;
  const w = img?.naturalWidth ?? VIEW;
  const h = img?.naturalHeight ?? VIEW;

  function zoomTo(z: number) {
    setPlace((p) => {
      const zoom = Math.min(MAX_ZOOM, Math.max(1, z));
      const k = zoom / p.zoom;                     // zoom about the centre of the square
      const c = VIEW / 2;
      return clamp({ zoom, x: c - (c - p.x) * k, y: c - (c - p.y) * k }, base, w, h);
    });
  }

  async function save() {
    if (!img) return;
    setSaving(true);
    setError(null);
    try {
      const s = base * place.zoom;
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = OUT;
      const ctx = canvas.getContext("2d");
      if (!ctx) throw new Error("This browser can't edit pictures.");
      ctx.fillStyle = "#fff";                      // a transparent PNG would turn black as a JPEG
      ctx.fillRect(0, 0, OUT, OUT);
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(img, -place.x / s, -place.y / s, VIEW / s, VIEW / s, 0, 0, OUT, OUT);
      await onSave(canvas.toDataURL("image/jpeg", 0.9));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setSaving(false);
    }
  }

  const s = base * place.zoom;
  return (
    <Frame open onOpenChange={(o) => { if (!o && !saving) onCancel(); }} title="Edit photo">
      <div
        className="relative mx-auto touch-none overflow-hidden rounded-lg bg-surface-2 select-none"
        style={{ width: VIEW, height: VIEW, cursor: dragging ? "grabbing" : "grab" }}
        onPointerDown={(e) => {
          (e.target as Element).setPointerCapture?.(e.pointerId);
          drag.current = { px: e.clientX, py: e.clientY, x: place.x, y: place.y };
          setDragging(true);
        }}
        onPointerMove={(e) => {
          const d = drag.current;
          if (!d) return;
          setPlace((p) => clamp({ ...p, x: d.x + e.clientX - d.px, y: d.y + e.clientY - d.py }, base, w, h));
        }}
        onPointerUp={() => { drag.current = null; setDragging(false); }}
        onPointerCancel={() => { drag.current = null; setDragging(false); }}
        onWheel={(e) => zoomTo(place.zoom * (e.deltaY < 0 ? 1.08 : 1 / 1.08))}
      >
        {src && (
          // eslint-disable-next-line @next/next/no-img-element -- a local file being edited, never uploaded as is
          <img
            src={src} alt="" draggable={false}
            className="pointer-events-none absolute top-0 left-0 max-w-none"
            style={{ width: w * s, height: h * s, transform: `translate(${place.x}px, ${place.y}px)` }}
          />
        )}
        {/* the circle that will be kept; outside it is dimmed */}
        <div className="pointer-events-none absolute inset-0 rounded-full shadow-[0_0_0_9999px_rgba(0,0,0,0.5)]" />
        <div className="pointer-events-none absolute inset-0 rounded-full border-2 border-white/80" />
      </div>

      <div className="mt-4 flex items-center gap-3 px-1">
        <button type="button" aria-label="Zoom out" className="text-ink-2 hover:text-ink" onClick={() => zoomTo(place.zoom / 1.2)}>
          <ZoomOut size={16} />
        </button>
        <input
          type="range" min={1} max={MAX_ZOOM} step={0.01} value={place.zoom} aria-label="Zoom"
          onChange={(e) => zoomTo(Number(e.target.value))}
          className="h-1 flex-1 cursor-pointer accent-[var(--ink,#141a1f)]"
        />
        <button type="button" aria-label="Zoom in" className="text-ink-2 hover:text-ink" onClick={() => zoomTo(place.zoom * 1.2)}>
          <ZoomIn size={16} />
        </button>
      </div>
      <p className="mt-2 text-center text-[12px] text-ink-3">Drag to move · scroll or slide to zoom</p>

      {(notImage || error) && (
        <p role="alert" className="mt-3 text-[13px] text-[var(--bad-ink)]">{notImage ? "That file isn't an image." : error}</p>
      )}

      <div className="mt-5 flex justify-end gap-2">
        <Button type="button" variant="default" onClick={onCancel} disabled={saving}>Cancel</Button>
        <Button type="button" variant="primary" onClick={() => void save()} disabled={!img || saving}>
          {saving ? "Saving…" : "Save photo"}
        </Button>
      </div>
    </Frame>
  );
}
