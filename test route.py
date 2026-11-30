import command_route


print("====================================")
print("        JARVIS COMMAND ROUTER")
print("====================================")
print()
print("Type a command.")
print("Type 'exit' to stop.")
print()


while True:

    command = input("You: ").strip()

    if command.lower() == "exit":
        print("JARVIS: Goodbye.")
        break

    # Send command to router
    result = command_route.process_command(command)

    # ==========================================
    # SECURITY REQUIRED
    # ==========================================

    if result.get("Authorization Required"):

        print()
        print("JARVIS:", result["Message"])

        # Security hasn't been configured
        if result.get("Security Configured") is False:
            print()
            print("JARVIS: Run this first:")
            print("python security.py setup")
            print()
            continue

        action = result.get("Action")

        print()
        print("====================================")
        print("        SECURITY VERIFICATION")
        print("====================================")
        print()
        print(f"Action requested: {action}")
        print()

        # Use normal input so you can SEE what you're typing.
        # This is only for testing the router.
        keyword = input("Enter security keyword: ")

        print()

        # Verify keyword and execute action if correct
        authorized_result = command_route.authorize_action(
            action,
            keyword
        )

        # --------------------------------------
        # SUCCESS
        # --------------------------------------

        if authorized_result.get("Success") is True:

            print("JARVIS: Authorization successful.")
            print(
                "JARVIS:",
                authorized_result.get("Result")
            )

        # --------------------------------------
        # FAILED AUTHORIZATION
        # --------------------------------------

        else:

            print(
                "JARVIS:",
                authorized_result.get(
                    "Message",
                    "Authorization failed."
                )
            )

        print()
        continue

    # ==========================================
    # NORMAL COMMAND
    # ==========================================

    print()
    print("JARVIS:", result)
    print()
