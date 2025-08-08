from flask import Flask, Response, send_from_directory
from flask_cors import CORS
import threading
import time
import io
import os

try:
    from picamera2 import Picamera2
    import cv2
    CAMERA_ENABLED = True
except ImportError:
    CAMERA_ENABLED = False

app = Flask(__name__)
CORS(app)

frame_lock = threading.Lock()
global_frame = None

def capture_frames():
    global global_frame
    if not CAMERA_ENABLED:
        return
    picam2 = Picamera2()
    picam2.start()
    while True:
        frame = picam2.capture_array()
        ret, jpeg = cv2.imencode('.jpg', frame)
        if ret:
            with frame_lock:
                global_frame = jpeg.tobytes()
        time.sleep(0.06)  # 16fps左右

@app.route('/video_feed')
def video_feed():
    def gen():
        while True:
            with frame_lock:
                frame = global_frame
            if frame is not None:
                yield (b'--frame\r\n'
                       b'Content-Type: image/jpeg\r\n\r\n' + frame + b'\r\n')
            time.sleep(0.06)
    return Response(gen(), mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route('/')
def index():
    return send_from_directory('.', 'camera.html')

@app.route('/camera.html')
def serve_html():
    return send_from_directory('.', 'camera.html')

if __name__ == '__main__':
    if CAMERA_ENABLED:
        t = threading.Thread(target=capture_frames, daemon=True)
        t.start()
    app.run(host='0.0.0.0', port=5000, threaded=True)
