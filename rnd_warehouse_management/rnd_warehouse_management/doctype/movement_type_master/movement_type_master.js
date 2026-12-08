// Copyright (c) 2025, MiniMax Agent and contributors
// For license information, please see license.txt

frappe.ui.form.on('Movement Type Master', {
    refresh: function(frm) {
        // Set default values for new documents
        if (frm.is_new()) {
            frm.set_value('is_active', 1);
            frm.set_value('authorization_level', 'Standard');
        }
    },
    
    category: function(frm) {
        // Auto-suggest stock_movement_type based on category
        if (frm.doc.category) {
            let suggested_movement_type = get_suggested_movement_type(frm.doc.category);
            if (suggested_movement_type && !frm.doc.stock_movement_type) {
                frm.set_value('stock_movement_type', suggested_movement_type);
            }
        }
    },
    
    stock_movement_type: function(frm) {
        // Auto-set warehouse requirements based on movement type
        if (frm.doc.stock_movement_type === 'Transfer') {
            frm.set_value('requires_source_warehouse', 1);
            frm.set_value('requires_target_warehouse', 1);
        } else if (frm.doc.stock_movement_type === 'Increase') {
            frm.set_value('requires_target_warehouse', 1);
            frm.set_value('requires_source_warehouse', 0);
        } else if (frm.doc.stock_movement_type === 'Decrease') {
            frm.set_value('requires_source_warehouse', 1);
            frm.set_value('requires_target_warehouse', 0);
        }
    },
    
    requires_approval: function(frm) {
        // Show authorization level field only if approval is required
        frm.toggle_reqd('authorization_level', frm.doc.requires_approval);
    }
});

function get_suggested_movement_type(category) {
    const mapping = {
        'Goods Receipt': 'Increase',
        'Goods Issue': 'Decrease',
        'Transfer Posting': 'Transfer',
        'Stock Adjustment': 'None',
        'Production': 'Decrease',
        'Reservation': 'None'
    };
    return mapping[category] || null;
}
