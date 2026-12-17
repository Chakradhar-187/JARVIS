import sys
sys.path.insert(0, '.')
errors = []

try:
    from app.automation.gmail_service import gmail_service
    print('[OK] gmail_service imported')
except Exception as e:
    errors.append(f'[FAIL] gmail_service: {e}')

try:
    from app.automation.camera_vision import camera_vision
    print('[OK] camera_vision imported')
except Exception as e:
    errors.append(f'[FAIL] camera_vision: {e}')

try:
    from app.automation.file_search_service import file_search_service
    print('[OK] file_search_service imported')
except Exception as e:
    errors.append(f'[FAIL] file_search_service: {e}')

try:
    from app.automation.intent_dispatcher import intent_dispatcher
    print('[OK] intent_dispatcher imported')
except Exception as e:
    errors.append(f'[FAIL] intent_dispatcher: {e}')
    sys.exit(1)

try:
    from app.automation.pending_actions import pending_action_manager
    print('[OK] pending_action_manager imported')
except Exception as e:
    errors.append(f'[FAIL] pending_actions: {e}')

try:
    r1 = intent_dispatcher.try_dispatch('check my emails')
    act1 = r1.get('action') if r1 else 'None'
    print(f'[OK] gmail check: action={act1}')
except Exception as e:
    errors.append(f'[FAIL] gmail intent: {e}')

try:
    r2 = intent_dispatcher.try_dispatch('find my resume file')
    act2 = r2.get('action') if r2 else 'None'
    print(f'[OK] file_search: action={act2}')
except Exception as e:
    errors.append(f'[FAIL] file_search intent: {e}')

try:
    r3 = intent_dispatcher.try_dispatch('pause the video')
    act3 = r3.get('action') if r3 else 'None'
    print(f'[OK] pause video: action={act3}')
except Exception as e:
    errors.append(f'[FAIL] pause video intent: {e}')

try:
    r4 = intent_dispatcher.try_dispatch('forward 20 seconds')
    act4 = r4.get('action') if r4 else 'None'
    print(f'[OK] forward: action={act4}')
except Exception as e:
    errors.append(f'[FAIL] forward intent: {e}')

try:
    r5 = intent_dispatcher.try_dispatch('write BST tree in C in notepad')
    act5 = r5.get('action') if r5 else 'None'
    print(f'[OK] notepad write: action={act5}')
except Exception as e:
    errors.append(f'[FAIL] notepad write intent: {e}')

if errors:
    print('\nFAILURES:')
    for err in errors:
        print(err)
    sys.exit(1)
else:
    print('\nAll checks passed!')
