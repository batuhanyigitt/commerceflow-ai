<?php
/**
 * Plugin Name: CommerceFlow review notes
 * Description: Lets CommerceFlow write an operator's review decision onto the order as a private note, and
 *              nothing else. WooCommerce has no "notes only" permission: its own notes API needs
 *              publish_shop_orders, which also allows creating orders and refunds. This endpoint needs only
 *              the commerceflow_write_review_notes capability, held by the "CommerceFlow note writer" role.
 *
 * POST /wp-json/commerceflow/v1/orders/<order_id>/review-notes   {"marker": "...", "note": "..."}
 *   201 {"note_id": 123, "created": true}    note added (private: the customer is not emailed)
 *   200 {"note_id": 123, "created": false}   a note with this marker already exists; nothing added
 *
 * Idempotent: CommerceFlow retries after timeouts, so a note is identified by its marker and never added twice.
 */

defined('ABSPATH') || exit;

const COMMERCEFLOW_NOTES_CAP = 'commerceflow_write_review_notes';
const COMMERCEFLOW_NOTES_ROLE = 'commerceflow_note_writer';
const COMMERCEFLOW_NOTE_MARKER = '/^\[CommerceFlow review #[1-9][0-9]{0,18}\]$/';
const COMMERCEFLOW_NOTE_MAX_BYTES = 6000; // CommerceFlow notes stay under 1,500 characters

add_action('init', function () {
    if (get_role(COMMERCEFLOW_NOTES_ROLE)) {
        return;
    }
    add_role(COMMERCEFLOW_NOTES_ROLE, 'CommerceFlow note writer', [
        'read' => true,
        COMMERCEFLOW_NOTES_CAP => true,
    ]);
});

add_action('rest_api_init', function () {
    register_rest_route('commerceflow/v1', '/orders/(?P<order_id>[0-9]+)/review-notes', [
        'methods' => 'POST',
        'callback' => 'commerceflow_add_review_note',
        'permission_callback' => function () {
            return current_user_can(COMMERCEFLOW_NOTES_CAP);
        },
        'args' => [
            'order_id' => ['type' => 'integer', 'required' => true, 'minimum' => 1],
            'marker' => ['type' => 'string', 'required' => true],
            'note' => ['type' => 'string', 'required' => true],
        ],
    ]);
});

/**
 * @param WP_REST_Request $request
 * @return WP_REST_Response|WP_Error
 */
function commerceflow_add_review_note($request)
{
    if (!function_exists('wc_get_order')) {
        return new WP_Error('commerceflow_woocommerce_inactive', 'WooCommerce is not active.', ['status' => 503]);
    }

    $marker = (string) $request['marker'];
    $note = sanitize_textarea_field((string) $request['note']);
    if (!preg_match(COMMERCEFLOW_NOTE_MARKER, $marker)) {
        return new WP_Error('commerceflow_bad_marker', 'The marker must look like [CommerceFlow review #123].', ['status' => 400]);
    }
    if (strpos($note, $marker) !== 0 || strlen($note) > COMMERCEFLOW_NOTE_MAX_BYTES) {
        return new WP_Error('commerceflow_bad_note', 'The note must start with its marker and be at most 6000 bytes.', ['status' => 400]);
    }

    $order = wc_get_order((int) $request['order_id']);
    if (!$order || $order->get_type() !== 'shop_order') {
        return new WP_Error('commerceflow_order_not_found', 'Order not found.', ['status' => 404]);
    }

    foreach (wc_get_order_notes(['order_id' => $order->get_id()]) as $existing) {
        if (strpos((string) $existing->content, $marker) === 0) {
            return new WP_REST_Response(['note_id' => (int) $existing->id, 'created' => false], 200);
        }
    }

    // false: a private note for the shop's staff. A customer note would email the customer.
    $note_id = $order->add_order_note($note, false);
    if (!$note_id) {
        return new WP_Error('commerceflow_note_failed', 'Could not add the note.', ['status' => 500]);
    }
    return new WP_REST_Response(['note_id' => (int) $note_id, 'created' => true], 201);
}
