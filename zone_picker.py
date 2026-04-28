# zone_picker.py — Draw parking zone on a photo and save with frame dimensions
# Usage: python zone_picker.py --image data/sample_frame.jpeg --slot 0
#
# IMPORTANT: Always run this on the ORIGINAL resolution image from your camera.
# The saved JSON stores frame_width/frame_height so app.py can scale correctly.

import cv2, json, os, argparse, numpy as np

points = []
img_orig = img_display = None

def draw_zone():
    global img_display
    img_display = img_orig.copy()
    if points:
        for i, pt in enumerate(points):
            cv2.circle(img_display, pt, 6, (0,255,0), -1)
            cv2.putText(img_display, str(i+1), (pt[0]+8,pt[1]-8), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0,255,0), 1)
        if len(points) > 1:
            for i in range(len(points)-1):
                cv2.line(img_display, points[i], points[i+1], (0,255,0), 2)
    if len(points) > 2:
        cv2.line(img_display, points[-1], points[0], (0,255,0), 2)
        overlay = img_display.copy()
        cv2.fillPoly(overlay, [np.array(points)], (0,200,0))
        cv2.addWeighted(overlay, 0.2, img_display, 0.8, 0, img_display)
    h = img_display.shape[0]
    cv2.putText(img_display, "Left-click: add | Right-click: undo | S: save | R: reset | Q: quit",
                (10,h-15), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255,255,0), 1)
    cv2.putText(img_display, f"Points: {len(points)}  |  Image: {img_orig.shape[1]}x{img_orig.shape[0]}",
                (10,22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0,255,255), 2)

def mouse_cb(event, x, y, flags, param):
    if event == cv2.EVENT_LBUTTONDOWN:
        points.append((x,y)); draw_zone()
    elif event == cv2.EVENT_RBUTTONDOWN:
        if points: points.pop(); draw_zone()

def main():
    global img_orig, img_display, points
    parser = argparse.ArgumentParser()
    parser.add_argument("--image",  default="data/sample_frame.jpeg")
    parser.add_argument("--slot",   default=None, type=int, help="Slot index (0-3). Omit for shared zone.")
    args = parser.parse_args()

    out_path = f"data/parking_zone_slot{args.slot}.json" if args.slot is not None else "data/parking_zone.json"

    if not os.path.exists(args.image):
        print(f"❌ Image not found: {args.image}")
        return

    img_orig = cv2.imread(args.image)
    if img_orig is None:
        print("❌ Cannot load image"); return

    frame_h, frame_w = img_orig.shape[:2]
    print(f"Image size: {frame_w}x{frame_h}")
    print(f"Zone will be saved to: {out_path}")

    # Load existing zone if present
    if os.path.exists(out_path):
        with open(out_path) as f:
            data = json.load(f)
            raw_pts = data.get("zone_points", [])
            # If stored at different resolution, rescale for display
            stored_w = data.get("frame_width",  frame_w)
            stored_h = data.get("frame_height", frame_h)
            sx, sy = frame_w/stored_w, frame_h/stored_h
            points = [(int(p[0]*sx), int(p[1]*sy)) for p in raw_pts]
        print(f"Loaded existing zone with {len(points)} points.")

    draw_zone()
    cv2.namedWindow("Zone Picker", cv2.WINDOW_NORMAL)
    cv2.setMouseCallback("Zone Picker", mouse_cb)

    while True:
        cv2.imshow("Zone Picker", img_display)
        key = cv2.waitKey(1) & 0xFF
        if key == ord('s'):
            if len(points) < 3:
                print("⚠️  Need at least 3 points"); continue
            os.makedirs("data", exist_ok=True)
            payload = {
                "zone_points":  points,
                "frame_width":  frame_w,   # ← saved so app.py can scale correctly
                "frame_height": frame_h,
            }
            with open(out_path, 'w') as f:
                json.dump(payload, f)
            print(f"✅ Saved {len(points)} points to {out_path}  (frame {frame_w}x{frame_h})")
        elif key == ord('r'):
            points.clear(); draw_zone(); print("Reset.")
        elif key in [ord('q'), 27]:
            break

    cv2.destroyAllWindows()

if __name__ == "__main__":
    main()
