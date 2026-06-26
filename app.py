import os
import json
import asyncio
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from google import genai
from google.genai import types

# 1. Force Google Auth to use your Service Account file
os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = "credentials-tts.json"

# 2. Extract Project ID from your Service Account file
try:
    with open("credentials-tts.json", "r") as f:
        service_account_info = json.load(f)
        PROJECT_ID = service_account_info["project_id"]
except Exception as e:
    print(f"Error reading credentials-tts.json: {e}")
    PROJECT_ID = "YOUR_PROJECT_ID"

LOCATION = "us-central1"
MODEL_ID = "gemini-live-2.5-flash-native-audio"

app = FastAPI()

# 3. Initialize the GenAI client specifically configured for Vertex AI
client = genai.Client(vertexai=True, project=PROJECT_ID, location=LOCATION)

@app.get("/")
async def serve_index():
    with open("index.html", "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())

@app.get("/processor.js")
async def serve_processor():
    with open("processor.js", "r", encoding="utf-8") as f:
        return HTMLResponse(f.read(), media_type="application/javascript")

@app.websocket("/ws/stream")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    await websocket.send_text("Backend connection established. Initializing Gemini Live session...")

    try:
        # Receive initialization parameters from frontend
        init_data = await websocket.receive_text()
        system_prompt = json.loads(init_data).get("system_prompt", "You are an IELTS tutor.")

        # Configure the SDK Live Session parameters
        config = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=types.Content(parts=[types.Part.from_text(text=system_prompt)])
        )

        await websocket.send_text(f"Connecting to Gemini Live Endpoint [{MODEL_ID}]...")
        
        # Open the upstream bidirectional stream connection using the official SDK
        async with client.aio.live.connect(model=MODEL_ID, config=config) as session:
            await websocket.send_text("Gemini Live Session successfully connected. Start speaking!")

            async def receive_from_browser():
                try:
                    while True:
                        # Optimization: Use native receive_bytes to avoid parsing structural dict frames
                        data = await websocket.receive_bytes()
                        await session.send_realtime_input(
                            audio=types.Blob(
                                data=data,
                                mime_type="audio/pcm;rate=16000"
                            )
                        )
                except WebSocketDisconnect:
                    pass
                except Exception as e:
                    await websocket.send_text(f"Browser stream error: {str(e)}")

            async def receive_from_gemini():
                try:
                    # FIX: Wrap in an outer loop to process multiple conversation turns
                    while True:
                        async for response in session.receive():
                            server_content = response.server_content
                            if server_content:
                                # Process incoming text audio chunks
                                if server_content.model_turn:
                                    for part in server_content.model_turn.parts:
                                        if part.inline_data:
                                            await websocket.send_bytes(part.inline_data.data)
                                
                                # Break the inner stream loop on turn completion so the outer loop 
                                # can catch the next conversational interaction turn cleanly.
                                if getattr(server_content, "turn_complete", False):
                                    break
                except Exception as e:
                    await websocket.send_text(f"Gemini connection stream exception: {str(e)}")

            await asyncio.gather(receive_from_browser(), receive_from_gemini())

    except Exception as e:
        error_msg = f"Session initialization aborted: {str(e)}"
        print(error_msg)
        try:
            await websocket.send_text(error_msg)
            await websocket.close()
        except:
            pass
