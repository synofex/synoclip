"""Download the face model for "Follow the speaker" once, if it is not already in the models folder.
Run with:  python -m studio.fetch_model
Speech models are fetched separately: python -m studio.local_asr fetch parakeet (README, Settings, Models)."""


def main():
    try:   # the face model for "Follow the speaker" (small); clips fall back to another layout without it
        from . import facetrack
        facetrack.fetch_model()
        print("Face model ready.")
    except Exception as e:  # noqa: BLE001
        print(f"Face model not downloaded ({e}); 'Follow the speaker' will use the blurred layout until it is.")


if __name__ == "__main__":
    main()
