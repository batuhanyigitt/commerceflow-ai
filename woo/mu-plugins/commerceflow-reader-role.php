<?php
/**
 * Plugin Name: CommerceFlow read-only role (DEV ONLY)
 * Description: Adds a "CommerceFlow reader" role that can read orders but not create or change them.
 *              The app's credentials belong to a user with this role (least privilege).
 */

add_action('init', function () {
    if (get_role('commerceflow_reader')) {
        return;
    }
    add_role('commerceflow_reader', 'CommerceFlow reader', [
        'read' => true,
        'read_private_shop_orders' => true,
        'read_shop_order' => true,
    ]);
});
