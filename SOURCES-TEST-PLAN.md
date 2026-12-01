# Sources test plan (Windows, Chrome or Edge)

Do one step at a time.

## Part A: Put the new files in place

1. Download `knowledge-galaxy-sources-update.zip` and open it. It has two files: `server.py` and `viewer\index.html`.
2. In File Explorer, go to `Desktop\Ai Assistant\knowledge-galaxy`.
3. Copy `server.py` into that folder. Choose **Replace the file in the destination**.
4. Open the `viewer` folder inside it and copy `index.html` there. Choose **Replace** again.
5. Restart the server, because `server.py` changed:
   - Close the black window where the server is running (click its X).
   - In the `knowledge-galaxy` folder, click the address bar, type `cmd`, press Enter.
   - Type `python server.py` and press Enter. You should see "Knowledge Galaxy running at http://127.0.0.1:4700".
6. In Chrome or Edge, open `http://127.0.0.1:4700` and press **Ctrl+F5**.
7. Click once on the black space so the browser allows sound. You hear "Galaxy online…".

## Part B: The three questions

Type each one and press Enter (or use the microphone). Wait for the voice to finish before the next one.

8. **Holds still:** `Good morning! Tell me a joke.`
   - Hear: a short greeting or joke.
   - See: the camera does **not** move, no side panel opens, no notes light up.
9. **Flies to one note:** `What rent are we aiming for in the lease renewal?`
   - While it is still speaking, the camera flies to **Lease Renewal Notes**, which lights up along with its direct neighbours, and the side panel opens on the right.
   - Hear: a short answer (about $7,100 a month). It does **not** read the note aloud. The note is on screen.
10. **Lights a cluster:** `Who are all our suppliers and what do we pay each of them?`
    - See: the camera does **not** fly anywhere. Four or more supplier notes (orange) light up together with the lines between them, and the side panel closes.
    - See: the source names appear as chips under the answer. Click one to fly to it.
11. **Holds still again:** `Thanks, that's great!`
    - See: nothing moves and the lit cluster from step 10 stays as it is.

## Good to know

- The model decides each time which notes it used, so steps 9 and 10 can vary slightly. Step 9 should always fly to one note, and step 10 should always light four or more without flying. If step 10 ever flies, tell me what it lit.
- Small talk is spotted before the camera is touched: the server labels every answer as "notes", "small talk" or "not covered", and only "notes" answers are allowed to move anything.
